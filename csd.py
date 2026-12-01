"""CSD v0.1. Motor local autónomo. Requiere Python 3.10+."""
import argparse
import csv
import hashlib
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import webbrowser
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath


SCHEMA = {
    "requirements": "id version title description type origin status acceptance_criteria".split(),
    "decisions": ("id title decision rationale alternatives origin author status approval_status "
                  "approval_evidence implementation_status verification_status verification_evidence date").split(),
    "changes": "id original_request date author status".split(),
    "relations": "source relation target".split(),
}
STATES = {
    "requirements": {"Proposed", "Accepted", "Rejected", "Retired"},
    "decisions": {"Proposed", "Accepted", "Rejected", "Superseded", "Retired"},
    "changes": {"Open", "Closed", "Withdrawn"},
}
PREFIX = {"requirements": "REQ", "decisions": "DEC", "changes": "CHG"}
NORMATIVE = {"Accepted", "Superseded", "Retired"}
FILES = {"implemented_by", "verified_by"}
BOTH = {"requirements", "decisions"}
RULES = {
    "satisfies": ({"decisions"}, {"requirements"}),
    "depends_on": (BOTH, BOTH), "conflicts_with": (BOTH, BOTH),
    "supersedes": ({"decisions"}, {"decisions"}),
    "implemented_by": (BOTH, {"file"}), "verified_by": (BOTH, {"file"}),
    "originates_from": (BOTH, {"changes"}),
}
BEGIN, END = "<!-- CSD:BEGIN -->", "<!-- CSD:END -->"
AGENTS = (BEGIN + "\n## CSD\n\nAntes de un cambio relevante lee .csd/PROTOCOL.md. "
          "Consulta el contexto con python .csd/csd.py query, show e impact. "
          "Registra las decisiones y ejecuta check y render.\n" + END + "\n")
csv.field_size_limit(16 * 1024 * 1024)


class Problem(Exception):
    """Error de uso, acceso o instalación."""


def git(root, *args):
    try:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    except FileNotFoundError as e:
        raise Problem("Se necesita Git en PATH para esta operación.") from e
    if p.returncode:
        raise Problem(p.stderr.decode("utf-8", "replace").strip() or "Falló la consulta Git.")
    return p.stdout


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if path.exists():
            tmp.chmod(path.stat().st_mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install(destination):
    root = Path(destination).resolve()
    if not root.is_dir() or Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))).resolve() != root:
        raise Problem("Indica la raíz de un repositorio Git existente.")
    folder = root / ".csd"
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise Problem(f"Destino incompatible: {folder}")
    source = Path(__file__).resolve().parent
    writes = {}
    for name in ["csd.py", "PROTOCOL.md", *(f"{table}.csv" for table in SCHEMA)]:
        path = folder / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise Problem(f"Destino incompatible: {path}")
        if name.endswith(".csv"):
            header = SCHEMA[path.stem]
            if path.exists():
                with path.open(encoding="utf-8-sig", newline="") as f:
                    if next(csv.reader(f, strict=True), []) != header:
                        raise Problem(f"Cabecera incompatible: {path}")
            else:
                writes[path] = (",".join(header) + "\n").encode()
        else:
            data = (source / name).read_bytes()
            if not path.exists():
                writes[path] = data
            elif path.read_bytes().replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
                raise Problem(f"Archivo preexistente diferente: {path}")
    agents = root / "AGENTS.md"
    if agents.is_symlink() or (agents.exists() and not agents.is_file()):
        raise Problem(f"Destino incompatible: {agents}")
    original = agents.read_bytes() if agents.exists() else b""
    content = original.decode("utf-8-sig")
    if BEGIN in content or END in content:
        if content.count(BEGIN) != 1 or content.count(END) != 1 or content.index(BEGIN) > content.index(END):
            raise Problem("Sección CSD incompleta o duplicada en AGENTS.md.")
    else:
        nl = b"\r\n" if b"\r\n" in original else b"\n"
        sep = (nl if original.endswith(b"\n") else nl * 2) if original else b""
        writes[agents] = original + sep + AGENTS.encode().replace(b"\n", nl)
    folder.mkdir(exist_ok=True)
    for path, payload in writes.items():
        atomic_write(path, payload)
    print(f"CSD en {root} · archivos escritos: {len(writes)}")


def row_key(table, row):
    if table == "requirements":
        return row["id"] + "@" + row["version"]
    return row["id"]


def version(row):
    value = row["version"]
    try:
        return int(value) if re.fullmatch(r"[1-9][0-9]*", value) else 0
    except ValueError:
        return 0


def diagnostic(level, key, message):
    return {"level": level, "record": key, "message": message}


class Registry:
    def __init__(self, root, commit=None):
        self.root = root
        self.rows = {}
        self.nodes = {}
        self.issues = []
        self.adj = defaultdict(list)
        self.versions = defaultdict(list)
        self.current_req = {}
        self.last_normative_version = {}
        self.effective_successors = defaultdict(set)
        self.evidence = {}
        for table, header in SCHEMA.items():
            rows = self.rows[table] = []
            name = f".csd/{table}.csv"
            if commit:
                stream = io.StringIO(git(root, "show", commit + ":" + name).decode("utf-8-sig"), newline="")
            else:
                stream = (root / name).open(encoding="utf-8-sig", newline="")
            with stream:
                reader = csv.reader(stream, strict=True)
                try:
                    if next(reader, None) != header:
                        self.issue(name, "Cabecera incorrecta o ausente.")
                        continue
                    for values in reader:
                        if len(values) != len(header):
                            self.issue(f"{name}:{reader.line_num}", "Número de campos incorrecto.")
                            continue
                        row = dict(zip(header, values))
                        rows.append(row)
                        if table == "relations":
                            continue
                        key = row_key(table, row)
                        if key in self.nodes:
                            self.issue(key, "Identificador duplicado o colisión de versión.")
                        self.nodes[key] = (table, row)
                        if table == "requirements":
                            self.versions[row["id"]].append(row)
                except csv.Error as e:
                    self.issue(f"{name}:{reader.line_num}", str(e))
        for ident, rows in self.versions.items():
            for row in sorted(rows, key=version):
                if row["status"] in {"Accepted", "Retired"}:
                    self.last_normative_version[ident] = version(row)
                if row["status"] == "Accepted":
                    self.current_req[ident] = row_key("requirements", row)
                elif row["status"] == "Retired":
                    self.current_req.pop(ident, None)
        for index, rel in enumerate(self.rows["relations"]):
            self.adj[rel["source"]].append(index)
            self.adj[target_key(rel)].append(index)
            if rel["relation"] == "supersedes":
                table, successor = self.nodes.get(rel["source"], (None, {}))
                if table == "decisions" and successor["status"] in NORMATIVE and authorized(successor):
                    self.effective_successors[rel["target"]].add(rel["source"])

    def issue(self, key, message, level="error"):
        self.issues.append(diagnostic(level, key, message))

    def phase(self, key):
        if key.startswith("file:"):
            return "archivo"
        if key not in self.nodes:
            return "desconocida"
        table, row = self.nodes[key]
        if table == "requirements":
            if self.current_req.get(row["id"]) == key:
                return "vigente"
            if version(row) < self.last_normative_version.get(row["id"], 0):
                return "histórica"
        elif table == "decisions" and row["status"] in NORMATIVE:
            if not authorized(row):
                return "indeterminada"
            if row["status"] == "Superseded" and not self.effective_successors[key]:
                return "vigente"
            if row["status"] == "Accepted":
                return "indeterminada" if self.effective_successors[key] else "vigente"
        elif row["status"] == "Open":
            return "vigente"
        if row["status"] == "Proposed":
            return "propuesta"
        return "histórica"


def target_key(rel):
    return ("file:" if rel["relation"] in FILES else "") + rel["target"]


def authorized(row):
    return (row["approval_status"] == "NotRequired"
            or (row["approval_status"] == "Approved" and approval_receipt(row)))


def approval_receipt(row):
    try:
        receipt = json.loads(row["approval_evidence"])
    except (ValueError, RecursionError):
        return False
    return (isinstance(receipt, dict) and valid_date(receipt.get("date"))
            and all(isinstance(receipt.get(f), str) and receipt[f].strip() for f in ("human", "reference")))


def summary(reg, key):
    table, row = reg.nodes[key]
    title = " ".join(row.get("title", row.get("original_request", "")).split())
    return {"id": key, "status": row["status"], "phase": reg.phase(key),
            "title": title[:120] + ("…" if len(title) > 120 else "")}


def page(items, args):
    selected = items[args.offset:args.offset + args.limit]
    return selected, {"total": len(items), "offset": args.offset, "returned": len(selected),
                      "omitted": len(items) - len(selected),
                      "truncated": len(selected) < len(items)}


def resolve(reg, ident, history):
    ident = ident.upper()
    if ident in reg.versions:
        if ident in reg.current_req:
            return reg.current_req[ident]
        if history:
            return row_key("requirements", max(reg.versions[ident], key=version))
        raise Problem("Sin versión vigente. Consulta query --history.")
    if ident in reg.nodes:
        return ident
    matches = sorted(k for k in reg.nodes if k.startswith(ident) and (history or reg.phase(k) == "vigente"))
    if len(matches) != 1:
        raise Problem(f"El prefijo {ident!r} coincide con {len(matches)} registros. Usa query --id y --history.")
    return matches[0]


def omitted_edges(reg, indices):
    return dict(sorted(Counter(reg.rows["relations"][i]["relation"] for i in indices).items()))


def query(reg, args):
    matches = []
    excluded = 0
    for key, (_, row) in sorted(reg.nodes.items()):
        if args.id and not any(key.startswith(value.upper()) for value in args.id):
            continue
        if args.status and row["status"] not in args.status:
            continue
        if args.text and args.text.casefold() not in " ".join([key, *row.values()]).casefold():
            continue
        if not (args.history or args.status) and reg.phase(key) != "vigente":
            excluded += 1
        else:
            matches.append(key)
    visible, paging = page(matches, args)
    links = {i for key in matches for i in reg.adj[key]}
    return {"records": [summary(reg, k) for k in visible], "page": paging,
            "excluded_by_scope": excluded, "omitted_relations": omitted_edges(reg, links)}


def rel_order(reg, i):
    row = reg.rows["relations"][i]
    return row["source"], row["relation"], row["target"]


def retrieve(reg, args):
    key = resolve(reg, args.identifier, args.history)
    reached = {key}
    queue = deque([(key, 0)])
    eligible, excluded, boundary = set(), set(), set()
    depth = args.depth if args.command == "impact" else 1
    ordered = []
    while queue:
        current, distance = queue.popleft()
        for i in sorted(reg.adj[current], key=lambda idx: rel_order(reg, idx)):
            if i in eligible:
                continue
            rel = reg.rows["relations"][i]
            target = target_key(rel)
            neighbor = target if current == rel["source"] else rel["source"]
            if distance >= depth:
                if args.command == "impact":
                    boundary.add(i)
                continue
            predecessor = args.command == "show" and rel["relation"] == "supersedes" and current == rel["source"]
            if not args.history and not predecessor and reg.phase(neighbor) not in {"vigente", "archivo"}:
                excluded.add(i)
                continue
            eligible.add(i)
            ordered.append(i)
            if neighbor not in reached:
                reached.add(neighbor)
                queue.append((neighbor, distance + 1))
    selected, paging = page(ordered, args)
    boundary -= eligible | excluded
    omitted = (eligible - set(selected)) | excluded | boundary
    result = {"record": summary(reg, key), "relations": [reg.rows["relations"][i] for i in selected],
              "page": paging, "excluded_by_scope": len(excluded), "depth_boundary": len(boundary),
              "omitted_relations": omitted_edges(reg, omitted)}
    if args.command == "show":
        result["record"] = {**reg.nodes[key][1], "key": key, "phase": reg.phase(key)}
        if reg.nodes[key][0] == "decisions":
            validate_decision(reg, key, reg.nodes[key][1], {}, {})
            result["evidence_state"] = reg.evidence[key]
            result["issues"] = reg.issues
    return result


def print_result(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
        return
    for label, data in result.items():
        if isinstance(data, list):
            for row in data:
                print(" · ".join(str(v) for v in row.values()))
        elif isinstance(data, dict) and label == "record":
            for field, value in data.items():
                print(f"{field}: {value}")
        else:
            print(f"{label}: {json.dumps(data, ensure_ascii=False)}")


def valid_date(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def valid_id(value, prefix):
    return re.fullmatch(prefix + r"-(?:00[1-9]|0[1-9][0-9]|[1-9][0-9]{2,})", value) is not None


def artifact_path(root, value):
    parts = value.split("/")
    win = PureWindowsPath(value)
    if (not value or win.anchor or "\\" in value or ":" in value or "\x00" in value
            or any(p in {"", ".", ".."} or PureWindowsPath(p).is_reserved() for p in parts)):
        raise ValueError("Ruta relativa no válida.")
    path = (root / PurePosixPath(value)).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Ruta fuera del repositorio.")
    return path


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_evidence(reg, key, row, cache, commits):
    raw = row["verification_evidence"]
    if row["verification_status"] == "Unverified":
        reg.evidence[key] = "Pendiente de verificación"
        if raw.strip():
            reg.issue(key, "Unverified con evidencia de ejecución declarada.")
        return
    reg.evidence[key] = "Evidencia ausente o inválida"
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError()
        oid = data.get("git")
        files = data.get("files")
        if (not isinstance(oid, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", oid)
                or type(data.get("dirty")) is not bool or not isinstance(files, dict) or not files
                or not all(isinstance(data.get(f), str) and data[f].strip() for f in ("command", "reference"))
                or not valid_date(data.get("date")) or data.get("result") != row["verification_status"]
                or not all(isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v) for v in files.values())):
            raise ValueError()
    except (ValueError, RecursionError):
        reg.issue(key, "Evidencia de ejecución ausente o inválida. Consulta PROTOCOL.md.")
        return
    stale = False
    if oid not in commits:
        try:
            commits[oid] = git(reg.root, "cat-file", "-t", oid).strip() == b"commit"
        except Problem:
            commits[oid] = False
    if not commits[oid]:
        stale = True
        reg.issue(key, "Commit de evidencia no disponible.", "warning")
    linked = {r["target"] for i in reg.adj[key] if (r := reg.rows["relations"][i])["relation"] in FILES
              and r["source"] == key}
    for name in sorted(linked - files.keys()):
        reg.issue(key, f"Archivo relacionado sin huella de ejecución: {name}", "warning")
        stale = True
    for name, expected in sorted(files.items()):
        try:
            path = artifact_path(reg.root, name)
            if path not in cache:
                cache[path] = fingerprint(path) if path.is_file() else None
            actual = cache[path]
        except (OSError, RuntimeError, ValueError):
            reg.issue(key, f"Ruta de evidencia inválida o ilegible: {name}")
            stale = True
            continue
        if actual != expected:
            reg.issue(key, f"Evidencia potencialmente obsoleta: {name}", "warning")
            stale = True
    reg.evidence[key] = "Potencialmente obsoleta" if stale else "Coincide con los artefactos actuales"


def validate_decision(reg, key, row, cache, commits):
    status, approval = row["status"], row["approval_status"]
    impl, verified = row["implementation_status"], row["verification_status"]
    if approval not in {"NotRequired", "Pending", "Approved", "Declined"}:
        reg.issue(key, "approval_status inválido.")
    if impl not in {"Pending", "Partial", "Implemented"}:
        reg.issue(key, "implementation_status inválido.")
    if verified not in {"Unverified", "Passed", "Failed"}:
        reg.issue(key, "verification_status inválido.")
    if status in NORMATIVE and approval not in {"Approved", "NotRequired"}:
        reg.issue(key, "Una decisión normativa requiere aprobación resuelta.")
    if (status == "Rejected" and approval not in {"NotRequired", "Declined"}) or (approval == "Declined" and status != "Rejected"):
        reg.issue(key, "Rechazo y aprobación incompatibles.")
    if (approval in {"Approved", "Declined"}) != bool(row["approval_evidence"].strip()):
        reg.issue(key, "Aprobación y evidencia de atribución humana incompatibles.")
    elif approval in {"Approved", "Declined"} and not approval_receipt(row):
        reg.issue(key, "La atribución humana necesita human, date y reference en un objeto JSON.")
    if (status not in NORMATIVE or approval in {"Pending", "Declined"}) and impl != "Pending":
        reg.issue(key, "Implementación sin decisión aceptada o autorización requerida.")
    if verified in {"Passed", "Failed"} and (impl == "Pending" or status not in NORMATIVE):
        reg.issue(key, "Verificación incompatible con implementación o estado normativo.")
    if not row["alternatives"].strip():
        reg.issue(key, "Sin alternativas documentadas.", "warning")
    validate_evidence(reg, key, row, cache, commits)


def validate(reg):
    cache, commits = {}, {}
    for table in STATES:
        for row in reg.rows[table]:
            key = row_key(table, row)
            for field, value in row.items():
                if not value.strip() and field not in {"alternatives", "approval_evidence", "verification_evidence"}:
                    reg.issue(key, f"Campo obligatorio ausente: {field}")
            if not valid_id(row["id"], PREFIX[table]):
                reg.issue(key, "ID no canónico.")
            if row["status"] not in STATES[table]:
                reg.issue(key, "Estado normativo o de cambio inválido.")
            if "date" in row and not valid_date(row["date"]):
                reg.issue(key, "Fecha inválida.")
            if "origin" in row and row["origin"] not in {"Human", "Agent"}:
                reg.issue(key, "Origen inválido.")
            if table == "requirements" and row["type"] not in {"Functional", "Quality", "Constraint"}:
                reg.issue(key, "Tipo de requisito inválido.")
            if table == "decisions":
                validate_decision(reg, key, row, cache, commits)
        ids = sorted({r["id"] for r in reg.rows[table] if valid_id(r["id"], PREFIX[table])},
                     key=lambda k: (len(k), k))
        for expected, ident in enumerate(ids, 1):
            if ident != f"{PREFIX[table]}-{expected:03d}":
                reg.issue(ident, "Hueco en la secuencia de IDs. Revisa el histórico.")
                break
    for ident, rows in reg.versions.items():
        active = False
        for number, row in enumerate(sorted(rows, key=version), 1):
            if version(row) != number:
                reg.issue(ident, "Versiones no consecutivas desde 1.")
            if row["status"] == "Accepted":
                active = True
            elif row["status"] == "Retired":
                if not active:
                    reg.issue(ident, "Retirada sin requisito vigente.")
                active = False
    validate_relations(reg)


def validate_relations(reg):
    seen, graph, successors = set(), defaultdict(set), defaultdict(set)
    for r in reg.rows["relations"]:
        src, kind, dst = r["source"], r["relation"], r["target"]
        edge = (src, kind, dst)
        if edge in seen:
            reg.issue(src, "Relación duplicada: " + repr(edge))
        seen.add(edge)
        if kind not in RULES:
            reg.issue(src, f"Tipo de relación inválido: {kind}")
            continue
        source_type, source = reg.nodes.get(src, (None, {}))
        if source_type not in RULES[kind][0]:
            reg.issue(src, f"Origen inexistente o incompatible con {kind}.")
        if kind in FILES:
            try:
                path = artifact_path(reg.root, dst)
                if not path.is_file():
                    historical = reg.phase(src) == "histórica"
                    reg.issue(src, f"Archivo {'histórico' if historical else 'relacionado'} ausente: {dst}",
                              "warning" if historical else "error")
            except (ValueError, OSError, RuntimeError):
                reg.issue(src, f"Ruta no válida: {dst}")
            continue
        dest_type, dest = reg.nodes.get(dst, (None, {}))
        if dest_type not in RULES[kind][1]:
            reg.issue(src, f"Destino inexistente o incompatible con {kind}: {dst}")
            continue
        if kind == "supersedes" and source_type == "decisions":
            graph[src].add(dst)
            if source["status"] in NORMATIVE and authorized(source):
                successors[dst].add(src)
                if dest["status"] != "Superseded":
                    reg.issue(src, f"La sustitución efectiva requiere predecesora Superseded: {dst}")
            elif source["status"] == "Proposed" and dest["status"] != "Accepted":
                reg.issue(src, f"La propuesta de sustitución requiere predecesora vigente: {dst}")
    for key, (table, row) in reg.nodes.items():
        if table == "decisions" and row["status"] == "Superseded" and len(successors[key]) != 1:
            reg.issue(key, "Una decisión sustituida debe tener una única sucesora efectiva.")
    # Eliminación topológica iterativa, también para cadenas históricas largas.
    counts = Counter(dst for edges in graph.values() for dst in edges)
    queue = deque(k for k in graph if not counts[k])
    while queue:
        for dst in graph.get(queue.popleft(), ()):
            counts[dst] -= 1
            if not counts[dst]:
                queue.append(dst)
    if any(counts.values()):
        reg.issue("supersedes", "Ciclo de sustitución.")


def compare(reg, ref):
    commit = git(reg.root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    base = Registry(reg.root, commit)
    for issue in base.issues:
        reg.issue(issue["record"], f"En la base {ref}: {issue['message']}")
    for key, (table, before) in base.nodes.items():
        if key not in reg.nodes:
            reg.issue(key, "Registro histórico eliminado.")
            continue
        _, after = reg.nodes[key]
        previous, current = before["status"], after["status"]
        fields = set(before) - {"status"}
        allowed = {previous}
        if table == "decisions":
            fields = {"id", "title", "date", "origin", "author"}
            if previous in NORMATIVE or previous == "Rejected":
                fields.update({"decision", "rationale", "alternatives", "approval_status", "approval_evidence"})
            if previous == "Proposed":
                allowed.update(STATES[table])
            elif previous == "Accepted":
                allowed.update({"Superseded", "Retired"})
            if before["approval_status"] in {"Pending", "Approved", "Declined"} and after["approval_status"] == "NotRequired":
                reg.issue(key, "Supresión de una aprobación requerida.")
        elif table == "requirements" and previous == "Proposed":
            allowed.add("Rejected")
            later = any(version(r) > version(before) and r["status"] in {"Accepted", "Retired"}
                        for r in base.versions[before["id"]])
            if not later:
                allowed.add("Accepted")
        elif table == "changes" and previous == "Open":
            allowed.update({"Closed", "Withdrawn"})
        if current not in allowed:
            reg.issue(key, f"Transición histórica inválida: {previous} → {current}")
        # Git puede convertir LF a CRLF incluso dentro de una celda CSV multilínea.
        changed = sorted(f for f in fields if before[f].replace("\r\n", "\n") != after[f].replace("\r\n", "\n"))
        if changed:
            reg.issue(key, "Contenido histórico alterado o identificador reutilizado: " + ", ".join(changed))
    old_edges = {tuple(r.values()) for r in base.rows["relations"]}
    new_edges = {tuple(r.values()) for r in reg.rows["relations"]}
    for edge in sorted(old_edges - new_edges):
        reg.issue(edge[0], "Relación histórica eliminada: " + repr(edge))
    for src, kind, dst in sorted(new_edges - old_edges):
        if kind == "supersedes" and src in base.nodes and base.nodes[src][1]["status"] != "Proposed":
            reg.issue(src, f"Sustitución retroactiva de {dst}. Registra una nueva decisión sucesora.")
    return commit


VIEWS = {"requirements": "Requisitos", "decisions": "Decisiones", "changes": "Cambios",
         "relations": "Relaciones", "coverage": "Cobertura", "integrity": "Integridad"}
# Campos de texto libre donde se buscan IDs citados literalmente.
TEXT_FIELDS = ("title", "description", "acceptance_criteria", "decision", "rationale", "alternatives",
               "original_request")
MENTION = re.compile(r"\b(?:REQ|DEC|CHG)-[0-9]{3,}(?:@[0-9]+)?\b")
# Etiquetas visibles en castellano. Los valores internos de los CSV no cambian.
TERMS = {
    "requirements": {"Proposed": "Propuesto", "Accepted": "Aceptado", "Rejected": "Rechazado", "Retired": "Retirado"},
    "decisions": {"Proposed": "Propuesta", "Accepted": "Aceptada", "Rejected": "Rechazada",
                  "Superseded": "Sustituida", "Retired": "Retirada"},
    "changes": {"Open": "Abierto", "Closed": "Cerrado", "Withdrawn": "Retirado"},
    "type": {"Functional": "Funcional", "Quality": "Calidad", "Constraint": "Restricción"},
    "origin": {"Human": "Persona", "Agent": "Agente"},
    "approval_status": {"NotRequired": "No requerida", "Pending": "Pendiente", "Approved": "Aprobada",
                        "Declined": "Denegada"},
    "implementation_status": {"Pending": "Pendiente", "Partial": "Parcial", "Implemented": "Implementada"},
    "verification_status": {"Unverified": "Sin verificar", "Passed": "Superada", "Failed": "Fallida"},
}
# Lectura de cada relación desde su origen y desde su destino.
RELATION_TERMS = {
    "satisfies": ("Satisface", "Satisfecho por"), "depends_on": ("Depende de", "Requerido por"),
    "conflicts_with": ("En conflicto con", "En conflicto con"), "supersedes": ("Sustituye a", "Sustituida por"),
    "implemented_by": ("Implementado en", "Implementa"), "verified_by": ("Verificado por", "Verifica"),
    "originates_from": ("Se origina en", "Origina"),
}
GROUPS = {"originates_from": "origin", "satisfies": "satisfies", "depends_on": "deps", "conflicts_with": "deps",
          "supersedes": "supersedes", "implemented_by": "files", "verified_by": "files"}
GROUP_TITLES = {
    "requirements": {"origin": "Origen", "satisfies": "Decisiones que lo satisfacen",
                     "deps": "Dependencias y conflictos", "files": "Implementación y pruebas"},
    "decisions": {"origin": "Origen", "satisfies": "Requisitos que satisface", "deps": "Dependencias y conflictos",
                  "supersedes": "Histórico de sustituciones", "files": "Implementación y pruebas"},
    "changes": {"origin": "Registros originados por esta petición"},
    "other": {"origin": "Origen", "satisfies": "Satisfacción de requisitos", "deps": "Dependencias y conflictos",
              "supersedes": "Histórico de sustituciones", "files": "Implementación y pruebas",
              "other": "Otras relaciones"},
}
# Agrupa los mensajes de validate() por la comprobación que los produce.
CHECKS = [
    ("Lectura de CSV e identidad de registros", ("Cabecera incorrecta", "Número de campos", "Identificador duplicado")),
    ("Campos obligatorios", ("Campo obligatorio ausente",)),
    ("Identificadores canónicos y secuencia", ("ID no canónico", "Hueco en la secuencia")),
    ("Valores permitidos", ("Estado normativo o de cambio inválido", "Fecha inválida", "Origen inválido",
                            "Tipo de requisito inválido", "approval_status inválido", "implementation_status inválido",
                            "verification_status inválido")),
    ("Versiones de requisitos", ("Versiones no consecutivas", "Retirada sin requisito vigente")),
    ("Coherencia de estados en decisiones", ("Una decisión normativa requiere", "Rechazo y aprobación",
                                             "Implementación sin decisión", "Verificación incompatible")),
    ("Atribución de aprobaciones", ("Aprobación y evidencia de atribución", "La atribución humana")),
    ("Alternativas documentadas", ("Sin alternativas",)),
    ("Evidencia de ejecución", ("Unverified con evidencia", "Evidencia de ejecución ausente", "Commit de evidencia",
                                "Archivo relacionado sin huella", "Ruta de evidencia", "Evidencia potencialmente")),
    ("Referencias entre registros", ("Relación duplicada", "Tipo de relación inválido", "Origen inexistente",
                                     "Destino inexistente")),
    ("Archivos enlazados", ("Archivo histórico ausente", "Archivo relacionado ausente", "Ruta no válida")),
    ("Sustituciones de decisiones", ("La sustitución efectiva", "La propuesta de sustitución",
                                     "Una decisión sustituida", "Ciclo de sustitución")),
]
LEVELS = {"error": "Error", "warning": "Advertencia"}
EVIDENCE_FIELDS = {"human": "Persona", "date": "Fecha", "reference": "Referencia", "git": "Commit",
                   "dirty": "Árbol con cambios", "files": "Archivos y huellas SHA-256", "command": "Comando",
                   "result": "Resultado"}
FILE_STATES = {"presente": "Presente en el árbol actual", "ausente": "Ausente del árbol actual",
               "ruta no válida": "Ruta no válida"}
ABBR = {"requirements": ("req.", "requisitos"), "decisions": ("dec.", "decisiones"), "changes": ("camb.", "cambios"),
        "file": ("arch.", "archivos"), None: ("rotas", "referencias sin registro")}
CSS = """
:root{--fg:#1d272b;--muted:#536569;--line:#d3dbdd;--soft:#e8edee;--bg:#f6f7f7;--panel:#fff;--accent:#0a5b69;
--sel:#e3eff1;--err:#9f2727;--warn:#7d5400;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
color:var(--fg);background:var(--bg)}
*{box-sizing:border-box}body{margin:0 auto;max-width:104rem;padding:.9rem clamp(1rem,2.5vw,2rem) 3rem;background:var(--bg)}
code,.id{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.88em}
a{color:var(--accent)}abbr{text-decoration:none}h2[tabindex]:focus{outline:none}a.id{font-weight:600;text-decoration:none;white-space:nowrap}a.id:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}[hidden]{display:none!important}
h1{font-size:1.15rem;margin:0}h1 .repo{font-weight:400;color:var(--muted)}h2{font-size:1.1rem;margin:.2rem 0 .5rem;line-height:1.35}
h3{font-size:.95rem;margin:1.25rem 0 .4rem}h4{font-size:.85rem;margin:.9rem 0 .3rem;color:var(--muted)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.top{display:flex;flex-wrap:wrap;gap:.2rem 1rem;align-items:baseline;padding-bottom:.6rem}
.prov{font-size:.82rem;color:var(--muted)}.prov summary{cursor:pointer}.prov[open]{flex-basis:100%}
.prov dl{background:var(--panel);border:1px solid var(--line);padding:.6rem .8rem;max-width:60rem}
.tabs{display:flex;border-bottom:1px solid var(--line);overflow-x:auto}
.tabs a{padding:.45rem .85rem;color:var(--muted);text-decoration:none;border-bottom:2px solid transparent;white-space:nowrap}
.tabs a[aria-current=page]{color:var(--fg);border-bottom-color:var(--accent);font-weight:600}
.count{margin-left:.35rem;font-size:.8rem;font-weight:400;color:var(--muted);font-variant-numeric:tabular-nums}
.toolbar{display:flex;flex-wrap:wrap;gap:.4rem .75rem;align-items:end;padding:.7rem 0 .6rem}
.toolbar label{display:grid;gap:.1rem;font-size:.8rem;color:var(--muted)}.toolbar .grow{flex:0 1 22rem}
input,select,button{font:inherit;font-size:.9rem;color:var(--fg);background:#fff;border:1px solid #9aabaf;border-radius:3px;padding:.28rem .5rem}
button{cursor:pointer}#search{width:100%}.hint,#results,#stray{font-size:.8rem;color:var(--muted);margin:0}
#stray{color:var(--warn)}.toolbar p{flex-basis:100%}
.workspace{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,42rem);gap:1.25rem;align-items:start}
body[data-tab=relations] .workspace,body[data-tab=coverage] .workspace,body[data-tab=integrity] .workspace{grid-template-columns:minmax(0,1fr)}
body[data-tab=relations] #detail,body[data-tab=coverage] #detail,body[data-tab=integrity] #detail,body[data-tab=coverage] .toolbar{display:none}
#coverage{padding-top:.8rem}#coverage .rel{width:auto;min-width:min(40rem,100%)}.matrix thead th:first-child{text-align:left}#coverage h4 small{font-weight:400}
.matrix{border-collapse:collapse;width:auto;font-size:.82rem;background:var(--panel)}
.matrix th,.matrix td{border:1px solid var(--soft);padding:.2rem .35rem;text-align:center}
.matrix thead th.v{writing-mode:vertical-rl;transform:rotate(180deg);vertical-align:bottom;padding:.35rem .2rem}
.matrix tbody th{text-align:left;font-weight:400}.matrix .sub{display:inline-block;max-width:18rem;vertical-align:bottom;margin-left:.4rem}
.matrix td.hit a{text-decoration:none;font-size:.95rem}.matrix tbody tr:hover>*{background:#f1f5f5}
.files-index th[scope=colgroup]{background:var(--bg);color:var(--fg);font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.depth{font-size:.85rem;color:var(--muted)}.depth button{font-size:.8rem;padding:.05rem .5rem;margin-left:.25rem}
.depth button[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:#fff}
.tree ul{margin:.15rem 0;padding-left:1.1rem}.tree>ul{padding-left:0;list-style:none}.tree li{margin:.15rem 0;font-size:.9rem}
.rel-label{color:var(--muted);font-size:.82rem}
#detail{position:sticky;top:.5rem;max-height:calc(100vh - 1rem);overflow:auto;background:var(--panel);border:1px solid var(--line);padding:.9rem 1.2rem 1.2rem}
#detail header{border-bottom:1px solid var(--soft);padding-bottom:.6rem}
.kind{margin:0;font-size:.8rem;color:var(--muted)}h2 .id{margin-right:.4rem;color:var(--accent);user-select:all}
.tools{margin:.2rem 0 .5rem;display:flex;gap:.5rem}.tools button{font-size:.8rem;padding:.15rem .5rem}.back{display:none}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%}
.list{background:var(--panel);border:1px solid var(--line)}
th{text-align:left;font-size:.78rem;font-weight:600;color:var(--muted);padding:.4rem .6rem;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:.38rem .6rem;border-top:1px solid var(--soft);vertical-align:top;overflow-wrap:anywhere}
.list td small,.list td.meta{font-size:.84rem}.list td.meta{white-space:nowrap}
tr[data-target]{cursor:pointer}tr[data-target]:hover{background:#f1f5f5}
tr.selected{background:var(--sel);box-shadow:inset 3px 0 var(--accent)}
.sub{display:block;font-size:.82rem;color:var(--muted);max-width:30rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
small,.muted{color:var(--muted)}.absent{color:var(--muted);font-style:italic}
.flag,.bad{color:var(--err);font-weight:600}.raw{font-size:.75rem;color:var(--muted)}
.literal{white-space:pre-wrap;overflow-wrap:anywhere;max-width:72ch;margin:0}
pre.literal{font:.8rem/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--bg);padding:.4rem .6rem}
.note{font-size:.85rem;color:var(--muted);max-width:80ch}
dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:.2rem 1rem;margin:.4rem 0}
dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}.facts{font-size:.9rem}
.rel{font-size:.88rem}.rel td:first-child{white-space:nowrap}.rel td{padding:.3rem .5rem}.rel th{padding:.3rem .5rem}
.files{margin:0;padding-left:1rem}.hash{font:.75rem ui-monospace,monospace;color:var(--muted);overflow-wrap:anywhere}
ul.issues{padding-left:1.1rem;margin:.3rem 0}
tr.error td:first-child,li.error{border-left:3px solid var(--err);padding-left:.5rem}tr.warning td:first-child,li.warning{border-left:3px solid var(--warn);padding-left:.5rem}
ul.issues li{list-style:none;margin:.2rem 0 .2rem -1.1rem}
.checks{max-width:56rem}.checks button{font-size:.8rem;padding:.1rem .45rem}
section>p:first-child{margin-top:0}
@media(max-width:960px){.workspace{grid-template-columns:minmax(0,1fr)}#detail{position:static;max-height:none}.back{display:inline-block}}
@media(max-width:640px){.list thead{display:none}.list tr{display:grid;grid-template-columns:auto minmax(0,1fr);gap:0 .6rem;padding:.45rem .6rem;border-top:1px solid var(--soft)}
.list td{border:0;padding:0}.list td:nth-child(n+3){grid-column:2}.list td.meta{white-space:normal}
tr.error td:first-child,tr.warning td:first-child{border:0;padding:0}.list td[data-label]::before{content:attr(data-label) ": ";color:var(--muted)}.matrix .sub{display:none}dl:not(.facts){display:block}dt{margin-top:.4rem}.facts dt{margin:0}}
"""
JS = """
'use strict';
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const sections = $$('main > section'), tabs = $$('.tabs a'), detail = document.getElementById('detail');
const search = document.getElementById('search'), info = document.getElementById('results');
const reset = document.getElementById('reset'), stray = document.getElementById('stray');
const placeholder = document.getElementById('placeholder'), articles = $$('article[data-key]', detail);
const selects = {status: document.getElementById('status'), kind: document.getElementById('kind'),
                 phase: document.getElementById('phase'), areas: document.getElementById('areas')};
const AREAS = {'-': 'Sin archivos enlazados', '.': 'Raíz del repositorio'};
const values = (row, name) => name === 'areas' ? (row.dataset.areas || '').split('|').filter(Boolean) : [row.dataset[name]].filter(Boolean);
const edges = $$('#relations table.list tbody tr').map(r => r.dataset);
const adj = new Map(), byKey = new Map(articles.map(a => [a.dataset.key, a]));
edges.forEach((e, i) => { for (const k of new Set([e.from, e.to])) { if (!adj.has(k)) adj.set(k, []); adj.get(k).push(i); } });
const rowsOf = new Map(sections.map(s => [s.id, $$('table.list tbody tr', s)]));
const rowFor = new Map(), haystack = new Map(), ids = new Map();
for (const a of articles) {
  ids.set(a.dataset.key.toUpperCase(), a.id);
  if (a.dataset.alias) ids.set(a.dataset.alias.toUpperCase(), a.id);
}
for (const list of rowsOf.values()) for (const row of list) {
  const a = row.dataset.target ? document.getElementById(row.dataset.target) : null;
  if (a) rowFor.set(a.id, row);
  haystack.set(row, (row.textContent + ' ' + (a ? a.textContent : '')).toLocaleLowerCase());
}
let state = {tab: sections[0].id, term: '', filters: {}, selected: {}, scroll: {}, depth: 2};
try { if (history.state && history.state.csd) state = Object.assign(state, history.state.csd); } catch (e) {}
let current = null, routed = null;
try { history.scrollRestoration = 'manual'; } catch (e) {}
function save() { try { history.replaceState({csd: state}, ''); } catch (e) {} }
const blank = () => ({status: '', kind: '', phase: '', areas: ''});
function filtersOf(id) { return state.filters[id] || (state.filters[id] = blank()); }
function fill(name, section, f) {
  const select = selects[name], seen = new Map();
  for (const row of rowsOf.get(section.id)) for (const v of values(row, name)) seen.set(v, name === 'areas' ? AREAS[v] || v : row.dataset[name + 'Text'] || v);
  const options = [...seen].sort((a, b) => a[1].localeCompare(b[1], 'es')).map(([v, t]) => new Option(t, v));
  select.replaceChildren(new Option('Todos', ''), ...options);
  if (!seen.has(f[name])) f[name] = '';
  select.value = f[name];
  select.previousElementSibling.textContent = section.dataset[name + 'Label'] || '';
  select.parentElement.hidden = seen.size < 2;
}
function apply() {
  const term = state.term.trim().toLocaleLowerCase();
  for (const s of sections) {
    const f = filtersOf(s.id), list = rowsOf.get(s.id);
    let n = 0;
    for (const row of list) {
      const ok = (!term || haystack.get(row).includes(term)) && Object.keys(selects).every(k => !f[k] || values(row, k).includes(f[k]));
      row.hidden = !ok;
      if (ok) n++;
    }
    const none = s.querySelector('.none');
    if (none) none.hidden = n > 0 || !list.length;
    tabs.find(t => t.hash === '#' + s.id).querySelector('.count').textContent = 'static' in s.dataset ? '' : n === list.length ? n : n + ' de ' + list.length;
    if (s.id === state.tab) {
      info.textContent = !list.length ? '' : n === list.length ? n + (n === 1 ? ' fila' : ' filas') : n + ' de ' + list.length + ' filas coinciden';
      reset.hidden = !(term || Object.values(f).some(Boolean));
    }
  }
  stray.hidden = !(current && current.hidden && current.closest('section') && !current.closest('section').hidden);
  save();
}
function activate(id) {
  const changed = id !== state.tab;
  if (changed) state.scroll[state.tab] = scrollY;
  state.tab = id;
  for (const s of sections) s.hidden = s.id !== id;
  for (const t of tabs) t.setAttribute('aria-current', t.hash === '#' + id ? 'page' : 'false');
  document.body.dataset.tab = id;
  const section = document.getElementById(id), f = filtersOf(id);
  for (const name in selects) fill(name, section, f);
  apply();
  if (changed) scrollTo(0, state.scroll[id] || 0);
}
function show(article, from) {
  for (const a of articles) a.hidden = a !== article;
  placeholder.hidden = !!article;
  if (current) { current.classList.remove('selected'); current.querySelector('a').removeAttribute('aria-current'); }
  current = article ? rowFor.get(article.id) || null : null;
  if (current) { current.classList.add('selected'); current.querySelector('a').setAttribute('aria-current', 'true'); }
  apply();
  if (!article) return;
  impact(article, state.depth);
  state.selected[article.dataset.table] = article.id;
  save();
  if (!from) return;
  detail.scrollTop = 0;
  const narrow = matchMedia('(max-width: 960px)').matches;
  if (current && !current.hidden && from !== 'list') current.scrollIntoView({block: 'nearest'});
  if (from === 'initial') return;
  if (from !== 'list' || narrow) article.querySelector('h2').focus({preventScroll: !narrow});
}
function route(from) {
  routed = location.hash;
  let id = location.hash.slice(1);
  try { id = decodeURIComponent(id); } catch (e) {}
  const el = id ? document.getElementById(id) : null;
  if (el && el.matches('article[data-key]')) {
    activate(el.dataset.table);
    return show(el, from);
  }
  activate(el && el.matches('main > section') ? el.id : state.tab);
  show(document.getElementById(state.selected[state.tab] || '') || null, null);
  if (from === 'initial') scrollTo(0, 0);
}
function impact(article, depth) {
  const root = article.dataset.key, box = article.querySelector('.tree');
  if (!box) return;
  for (const b of article.querySelectorAll('[data-depth]')) b.setAttribute('aria-pressed', String(+b.dataset.depth === depth));
  // Recorrido en anchura sin dirección, como el comando impact: cada registro aparece una vez.
  const children = new Map(), seen = new Set([root]), used = new Set(), beyond = new Set(), queue = [[root, 0]];
  while (queue.length) {
    const [key, d] = queue.shift();
    for (const i of adj.get(key) || []) {
      if (used.has(i)) continue;
      if (d >= depth) { beyond.add(i); continue; }
      const e = edges[i], out = e.from === key, other = out ? e.to : e.from, repeat = seen.has(other);
      used.add(i);
      if (!children.has(key)) children.set(key, []);
      children.get(key).push({e, out, other, repeat});
      if (!repeat) { seen.add(other); if (!other.startsWith('file:')) queue.push([other, d + 1]); }
    }
  }
  for (const i of used) beyond.delete(i);
  const make = (tag, text, cls) => { const el = document.createElement(tag); el.textContent = text; if (cls) el.className = cls; return el; };
  const list = key => {
    const ul = document.createElement('ul');
    for (const c of children.get(key) || []) {
      const li = document.createElement('li'), a = byKey.get(c.other);
      li.append(make('span', (c.out ? c.e.out : c.e.in) || c.e.kind + (c.out ? ' →' : ' ←'), 'rel-label'), ' ');
      if (c.other.startsWith('file:')) li.append(make('code', c.other.slice(5)));
      else if (a) {
        const link = make('a', c.other, 'id');
        link.href = '#' + a.id;
        li.append(link, ' ' + (a.dataset.summary || '') + ' ', make('small', a.dataset.state || ''));
      } else li.append(make('code', c.other, 'id'), ' ', make('span', 'sin registro', 'flag'));
      if (c.repeat) li.append(' ', make('small', '(ya listado)'));
      else if (children.has(c.other)) li.append(list(c.other));
      ul.append(li);
    }
    return ul;
  };
  box.replaceChildren(children.size ? list(root) : make('p', 'Sin relaciones registradas.', 'note'));
  if (beyond.size) box.append(make('p', beyond.size + (beyond.size === 1 ? ' relación queda' : ' relaciones quedan') + ' más allá de la profundidad ' + depth + '.', 'note'));
}
function navigate(hash, from) {
  if (hash !== location.hash) {
    save();
    try { history.pushState({csd: state}, '', hash); } catch (e) { location.hash = hash; return; }
  }
  route(from);
}
function copy(button) {
  const done = ok => { button.textContent = ok ? 'Copiado' : 'ID seleccionado'; setTimeout(() => { button.textContent = 'Copiar ID'; }, 1600); };
  const fallback = () => {
    const range = document.createRange(), sel = getSelection();
    range.selectNodeContents(button.closest('header').querySelector('h2 .id'));
    sel.removeAllRanges(); sel.addRange(range);
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (e) {}
    done(ok);
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(button.dataset.copy).then(() => done(true), fallback);
  else fallback();
}
document.addEventListener('click', e => {
  if (e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  const a = e.target.closest('a[href^="#"]');
  if (a) {
    e.preventDefault();
    return navigate(a.hash, a.closest('main tr[data-target]') ? 'list' : 'link');
  }
  const button = e.target.closest('button');
  if (button && button.classList.contains('copy')) return copy(button);
  if (button && button.dataset.depth) {
    state.depth = +button.dataset.depth;
    impact(button.closest('article'), state.depth);
    return save();
  }
  if (button && button.classList.contains('back')) {
    if (current && !current.hidden) { current.scrollIntoView({block: 'center'}); current.querySelector('a').focus({preventScroll: true}); }
    else scrollTo(0, 0);
    return;
  }
  if (button && button.dataset.check) {
    Object.assign(filtersOf('integrity'), {status: '', kind: button.dataset.check});
    activate('integrity');
    return document.getElementById('issues').scrollIntoView();
  }
  const row = e.target.closest('main tr[data-target]');
  if (row && !button && !String(getSelection())) navigate('#' + row.dataset.target, 'list');
});
document.addEventListener('keydown', e => {
  if (e.key === '/' && !e.target.closest('input, select, textarea')) { e.preventDefault(); search.focus(); search.select(); return; }
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
  const row = e.target.closest('main table.list tr');
  if (!row) return;
  const list = $$('tr:not([hidden])', row.parentElement).filter(r => r.querySelector('a'));
  const next = list[list.indexOf(row) + (e.key === 'ArrowDown' ? 1 : -1)];
  if (next) { e.preventDefault(); next.querySelector('a').focus(); }
});
search.addEventListener('input', () => { state.term = search.value; apply(); });
search.addEventListener('keydown', e => {
  const hit = e.key === 'Enter' && ids.get(search.value.trim().toUpperCase());
  if (hit) { e.preventDefault(); navigate('#' + hit, 'link'); }
});
for (const name in selects) selects[name].addEventListener('change', () => { filtersOf(state.tab)[name] = selects[name].value; apply(); });
reset.addEventListener('click', () => {
  state.term = search.value = '';
  state.filters[state.tab] = blank();
  activate(state.tab);
  search.focus();
});
for (const type of ['popstate', 'hashchange']) addEventListener(type, () => { if (location.hash !== routed) route('history'); });
search.value = state.term;
route('initial');
"""


def snapshot_ref(root):
    try:
        oid = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    except Problem:
        oid = "sin commit disponible"
    try:
        dirty = git(root, "status", "--porcelain", "--untracked-files=normal", "--", ".",
                    ":(exclude).csd/explorer.html")
        return oid, "con cambios locales" if dirty else "árbol limpio"
    except Problem:
        return oid, "estado del árbol desconocido"


def excerpt(text, limit=110):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first = " ".join(lines[0].split()) if lines else ""
    if len(first) > limit:
        return first[:limit].rsplit(" ", 1)[0] + "…"
    return first + (" …" if len(lines) > 1 else "")


def check_name(issue):
    if issue["record"].startswith(".csd/"):
        return CHECKS[0][0]
    for name, prefixes in CHECKS:
        if issue["message"].startswith(prefixes):
            return name
    return "Otras incidencias"


def render(reg):
    import base64
    esc = html.escape
    nodes, relations = reg.nodes, reg.rows["relations"]
    anchors = {k: k if re.fullmatch(r"(?:REQ|DEC|CHG)-[0-9]+(?:@[0-9]+)?", k) else f"record-{i}"
               for i, k in enumerate(sorted(nodes))}
    alias_of = {}
    for ident, rows in reg.versions.items():
        alias_of[reg.current_req.get(ident) or row_key("requirements", max(rows, key=version))] = ident
    alias_target = {ident: key for key, ident in alias_of.items()}
    by_record = defaultdict(list)
    for issue in reg.issues:
        by_record[issue["record"]].append(issue)
    file_cache = {}

    def file_state(value):
        if value not in file_cache:
            try:
                file_cache[value] = "presente" if artifact_path(reg.root, value).is_file() else "ausente"
            except (ValueError, OSError, RuntimeError):
                file_cache[value] = "ruta no válida"
        return file_cache[value]

    def term(table, field, value):
        return TERMS.get(table if field == "status" else field, {}).get(value, value)

    def enum(table, field, value):
        if not value.strip():
            return '<span class="absent">No registrado</span>'
        label = term(table, field, value)
        return esc(label) + (f' <code class="raw">{esc(value)}</code>' if label != value else "")

    def attrs(**data):
        return "".join(f' data-{k.rstrip("_").replace("_", "-")}="{esc(v)}"' for k, v in data.items() if v)

    def title_of(key):
        table, row = nodes[key]
        return excerpt(row["original_request"]) if table == "changes" else " ".join(row["title"].split())

    def ref(key):
        if key in anchors:
            return f'<a class="id" href="#{anchors[key]}">{esc(key)}</a>'
        return f'<code class="id">{esc(key)}</code> <span class="flag">sin registro</span>'

    def issue_ref(record):
        if record in anchors:
            return ref(record)
        if record in alias_target:
            return f'<a class="id" href="#{anchors[alias_target[record]]}">{esc(record)}</a>'
        return f"<code>{esc(record)}</code>"

    def phase_text(phase):
        return phase[:1].upper() + phase[1:]

    def state_of(key):
        if key not in nodes:
            return '<span class="absent">No consta en los CSV</span>'
        table, row = nodes[key]
        text = f'{esc(term(table, "status", row["status"]))} · {esc(reg.phase(key))}'
        if table == "decisions":
            text += (f'<br><small>Impl.: {esc(term(table, "implementation_status", row["implementation_status"]))}'
                     f' · Verif.: {esc(term(table, "verification_status", row["verification_status"]))}</small>')
        return text

    def links_cell(key):
        others = {target_key(r) if r["source"] == key else r["source"] for r in (relations[i] for i in reg.adj[key])}
        counts = Counter("file" if o.startswith("file:") else nodes.get(o, (None,))[0] for o in others)
        if not counts:
            return '<span class="absent" title="Sin relaciones registradas">—</span>'
        return " · ".join(f'{counts[t]} <abbr title="{ABBR[t][1]}">{ABBR[t][0]}</abbr>' for t in ABBR if counts[t])

    def endpoint(key):
        sub = f'<span class="sub">{esc(title_of(key))}</span>' if key in nodes else ""
        return ref(key) + sub

    def trace(key, table):
        groups = defaultdict(list)
        for i in sorted(set(reg.adj[key]), key=lambda n: rel_order(reg, n)):
            r = relations[i]
            kind, outgoing = r["relation"], r["source"] == key
            names = RELATION_TERMS.get(kind)
            label = names[0 if outgoing else 1] if names else kind + (" →" if outgoing else " ←")
            cells = f'<td>{esc(label)}<br><code class="raw">{esc(kind)}</code></td>'
            if kind in FILES and outgoing:
                cells += (f'<td><code>{esc(r["target"])}</code></td>'
                          f'<td colspan="2">{FILE_STATES[file_state(r["target"])]}</td>')
            else:
                other = r["target"] if outgoing else r["source"]
                title = esc(title_of(other)) if other in nodes else ""
                cells += f"<td>{ref(other)}</td><td>{title}</td><td>{state_of(other)}</td>"
            groups[GROUPS.get(kind, "other")].append(f"<tr>{cells}</tr>")
        titles = GROUP_TITLES[table]
        out, empty = [], []
        for group in [*titles, *(g for g in groups if g not in titles)]:
            title = titles.get(group) or GROUP_TITLES["other"][group]
            if not groups.get(group):
                empty.append(title)
                continue
            head = ("<th>Relación</th><th>Archivo</th><th colspan=\"2\">Comprobación</th>" if group == "files" else
                    "<th>Relación</th><th>Registro</th><th>Título</th><th>Estado · vigencia</th>")
            out.append(f'<h4>{esc(title)}</h4><div class="wrap"><table class="rel"><thead><tr>{head}</tr></thead>'
                       f'<tbody>{"".join(groups[group])}</tbody></table></div>')
        if empty:
            out.append(f'<p class="note">Sin relaciones registradas en relations.csv: {esc(", ".join(empty))}.</p>')
        return "<section><h3>Trazabilidad</h3>" + "".join(out) + "</section>"

    def evidence(raw):
        if not raw.strip():
            return '<span class="absent">No registrada</span>'
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            return f'<pre class="literal">{esc(raw)}</pre>'
        items = []
        for k, v in data.items():
            if k == "files" and isinstance(v, dict):
                value = '<ul class="files">' + "".join(
                    f'<li><code>{esc(str(p))}</code><br><span class="hash">{esc(str(h))}</span></li>'
                    for p, h in v.items()) + "</ul>"
            elif isinstance(v, bool):
                value = "Sí" if v else "No"
            else:
                value = esc(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
            items.append(f"<dt>{esc(EVIDENCE_FIELDS.get(k, k))}</dt><dd>{value}</dd>")
        return (f'<dl>{"".join(items)}</dl><details><summary class="muted">JSON literal</summary>'
                f'<pre class="literal">{esc(raw)}</pre></details>')

    def block(title, value, absent="No registrado"):
        body = f'<div class="literal">{esc(value)}</div>' if value.strip() else f'<p class="absent">{absent}</p>'
        return f"<section><h3>{title}</h3>{body}</section>"

    def facts(pairs):
        return '<dl class="facts">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in pairs) + "</dl>"

    def integrity(key, table, row):
        found = by_record.get(key, []) + (by_record.get(row["id"], []) if table == "requirements" else [])
        if not found:
            return ('<section><h3>Integridad</h3><p class="note">Sin incidencias estructurales para este registro '
                    'en esta instantánea.</p></section>')
        items = "".join(f'<li class="{esc(i["level"])}"><b>{LEVELS.get(i["level"], esc(i["level"]))}</b> · '
                        f'{esc(check_name(i))} · {esc(i["message"])}</li>' for i in found)
        return f'<section><h3>Integridad</h3><ul class="issues">{items}</ul></section>'

    def vigencia(key, table):
        phase = reg.phase(key)
        note = ""
        if table == "decisions" and phase == "indeterminada":
            note = ('<br><small>No consta la aprobación requerida, o existe una sucesora efectiva sin que '
                    'esta decisión figure como Superseded.</small>')
        return esc(phase) + note

    def base(key):
        return key.split("@", 1)[0]

    related = defaultdict(set)
    out_kinds, in_kinds = defaultdict(set), defaultdict(set)
    for r in relations:
        a, b = base(r["source"]), base(target_key(r))
        related[a].add(b)
        related[b].add(a)
        out_kinds[r["source"]].add(r["relation"])
        in_kinds[target_key(r)].add(r["relation"])

    def mentions(row):
        text = " ".join(row.get(f, "") for f in TEXT_FIELDS)
        return [m for m in sorted(set(MENTION.findall(text))) if base(m) != row["id"] and base(m) not in related[row["id"]]]

    def mention_ref(m):
        key = m if m in anchors else alias_target.get(m)
        if key:
            return f'<a class="id" href="#{anchors[key]}">{esc(m)}</a> {esc(title_of(key))}'
        return f'<code class="id">{esc(m)}</code> <span class="flag">no consta en los CSV</span>'

    def areas_of(key):
        dirs = {PurePosixPath(relations[i]["target"]).parent.as_posix() for i in reg.adj[key]
                if relations[i]["relation"] in FILES and relations[i]["source"] == key}
        return "|".join(sorted(dirs)) or "-"

    impact_html = ('<section><h3>Impacto</h3><p class="note">Registros alcanzables siguiendo las relaciones registradas en '
                   'ambos sentidos, como <code>csd impact --history</code>. Incluye propuestas e histórico.</p>'
                   '<p class="depth" role="group" aria-label="Profundidad">Profundidad'
                   + "".join(f'<button type="button" data-depth="{d}" aria-pressed="{str(d == 2).lower()}">{d}</button>'
                             for d in (1, 2, 3)) + '</p><div class="tree"></div></section>')
    all_mentions = []

    lists = {table: [] for table in STATES}
    articles = []
    for table in STATES:
        for row in reg.rows[table]:
            key = row_key(table, row)
            if key not in anchors:
                continue
            anchor, phase = anchors[key], reg.phase(key)
            status_text = term(table, "status", row["status"])
            common = dict(target=anchor, status=row["status"], status_text=status_text, phase=phase,
                          phase_text=phase_text(phase))
            id_cell = f'<td><a class="id" href="#{anchor}">{esc(key)}</a></td>'
            state_cell = f'<td class="meta">{esc(status_text)}<br><small>{esc(phase)}</small></td>'
            if table == "requirements":
                versions = sorted(reg.versions[row["id"]], key=version)
                lists[table].append(
                    f'<tr{attrs(**common, kind=row["type"], kind_text=term(table, "type", row["type"]), areas=areas_of(key))}>{id_cell}'
                    f'<td>{esc(title_of(key))}</td><td class="meta">{esc(term(table, "type", row["type"]))}</td>'
                    f'{state_cell}<td class="meta">{links_cell(key)}</td></tr>')
                kind = "Requisito · versión " + esc(row["version"]) + (
                    f" · {len(versions)} versiones registradas" if len(versions) > 1 else "")
                head = facts([("Estado", enum(table, "status", row["status"])), ("Vigencia", vigencia(key, table)),
                              ("Tipo", enum(table, "type", row["type"])), ("Origen", enum(table, "origin", row["origin"]))])
                body = [block("Descripción", row["description"]),
                        block("Criterios de aceptación", row["acceptance_criteria"]), trace(key, table)]
                if len(versions) > 1:
                    body.append("<section><h3>Versiones</h3><div class=\"wrap\"><table class=\"rel\"><tbody>" + "".join(
                        f'<tr><td>{ref(row_key(table, v))}{" <small>(esta versión)</small>" if v is row else ""}</td>'
                        f'<td>{esc(" ".join(v["title"].split()))}</td><td>{state_of(row_key(table, v))}</td></tr>'
                        for v in versions) + "</tbody></table></div></section>")
            elif table == "decisions":
                verification = row["verification_status"]
                lists[table].append(
                    f'<tr{attrs(**common, kind=verification, kind_text=term(table, "verification_status", verification), areas=areas_of(key))}>'
                    f'{id_cell}<td>{esc(title_of(key))}</td>{state_cell}'
                    + "".join(f'<td class="meta" data-label="{label}">{esc(term(table, f, row[f]))}</td>'
                              for f, label in (("approval_status", "Aprobación"), ("implementation_status", "Implementación"),
                                               ("verification_status", "Verificación"))) + "</tr>")
                kind = "Decisión"
                head = facts([("Estado", enum(table, "status", row["status"])), ("Vigencia", vigencia(key, table)),
                              ("Origen", enum(table, "origin", row["origin"])), ("Autor", esc(row["author"])),
                              ("Fecha", esc(row["date"]))])
                state = reg.evidence.get(key, "")
                caveat = ("<br><small>Describe los artefactos cuyas huellas constan. No acredita el entorno ni el "
                          "comportamiento del resto del árbol.</small>") if state.startswith("Coincide") else ""
                body = [block("Decisión", row["decision"]), block("Justificación", row["rationale"]),
                        block("Alternativas consideradas", row["alternatives"], "No registradas"), trace(key, table),
                        "<section><h3>Aprobación</h3>" + facts([
                            ("Estado", enum(table, "approval_status", row["approval_status"])),
                            ("Evidencia", evidence(row["approval_evidence"]))]) + "</section>",
                        "<section><h3>Implementación y verificación</h3>" + facts([
                            ("Implementación", enum(table, "implementation_status", row["implementation_status"])),
                            ("Verificación", enum(table, "verification_status", verification)),
                            ("Vigencia de evidencia", (esc(state) + caveat) if state else '<span class="absent">No evaluada</span>'),
                            ("Evidencia de ejecución", evidence(row["verification_evidence"]))]) + "</section>"]
            else:
                lists[table].append(
                    f'<tr{attrs(**common)}>{id_cell}<td>{esc(title_of(key))}</td>'
                    f'<td class="meta">{esc(row["date"])}<br><small>{esc(row["author"])}</small></td>'
                    f'{state_cell}<td class="meta">{links_cell(key)}</td></tr>')
                kind = "Petición de cambio"
                head = facts([("Estado", enum(table, "status", row["status"])), ("Vigencia", vigencia(key, table)),
                              ("Fecha", esc(row["date"])), ("Autor", esc(row["author"]))])
                head += ('<p class="note">El estado indica si la petición sigue abierta. CSD no registra el resultado '
                         'de una petición: consulta los registros originados y su implementación y verificación.</p>')
                body = [block("Petición original", row["original_request"]), trace(key, table)]
            title = esc(title_of(key)) if table != "changes" else ""
            alias = f' data-alias="{esc(alias_of[key])}"' if key in alias_of else ""
            body.append(impact_html)
            found = mentions(row)
            all_mentions.extend((key, m) for m in found)
            if found:
                body.append('<section><h3>Menciones en el texto sin relación registrada</h3><p class="note">IDs citados '
                            'en los campos de texto de este registro sin ninguna relación entre ambos en relations.csv. '
                            'No son relaciones; pueden señalar una relación omitida.</p><ul>'
                            + "".join(f"<li>{mention_ref(m)}</li>" for m in found) + "</ul></section>")
            articles.append(
                f'<article id="{anchor}" data-key="{esc(key)}" data-table="{table}"{alias}'
                f' data-summary="{esc(title_of(key))}" data-state="{esc(term(table, "status", row["status"]))} · {esc(phase)}" hidden><header>'
                f'<p class="kind">{kind}</p><h2 tabindex="-1"><span class="id">{esc(key)}</span>{title}</h2>'
                f'<p class="tools"><button type="button" class="copy" data-copy="{esc(key)}" aria-live="polite">'
                f'Copiar ID</button><button type="button" class="back">Volver a la lista</button></p>{head}</header>'
                + "".join(body) + integrity(key, table, row) + "</article>")

    relation_rows = []
    for r in relations:
        src, kind, dst = r["source"], r["relation"], r["target"]
        names = RELATION_TERMS.get(kind)
        src_table = nodes.get(src, (None,))[0]
        if kind not in RULES:
            check = "Tipo de relación no reconocido"
        elif src_table is None:
            check = "Origen sin registro"
        elif src_table not in RULES[kind][0]:
            check = "Tipos incompatibles"
        elif kind in FILES:
            check = "Archivo " + {"presente": "presente", "ausente": "ausente"}.get(file_state(dst), "con ruta no válida")
        elif dst not in nodes:
            check = "Destino sin registro"
        elif nodes[dst][0] not in RULES[kind][1]:
            check = "Tipos incompatibles"
        else:
            check = "Extremos registrados"
        ok = check in {"Extremos registrados", "Archivo presente"}
        phase = reg.phase(src)
        relation_rows.append(
            f'<tr{attrs(status=check, kind=kind, kind_text=f"{names[0]} ({kind})" if names else kind, phase=phase, phase_text=phase_text(phase), from_=src, to=target_key(r), out=names[0] if names else "", in_=names[1] if names else "")}>'
            f'<td>{endpoint(src)}</td><td class="meta">{esc(names[0]) if names else ""} <code class="raw">{esc(kind)}</code></td>'
            f'<td>{f"<code>{esc(dst)}</code>" if kind in FILES else endpoint(dst)}</td>'
            f'<td class="meta{"" if ok else " bad"}">{esc(check)}</td></tr>')

    levels = Counter(i["level"] for i in reg.issues)
    by_check = defaultdict(Counter)
    issue_rows = []
    for issue in sorted(reg.issues, key=lambda i: i["level"] != "error"):
        name, level = check_name(issue), issue["level"]
        by_check[name][level] += 1
        issue_rows.append(
            f'<tr class="{esc(level)}"{attrs(status=level, status_text=LEVELS.get(level, level), kind=name)}>'
            f'<td class="meta"><b>{LEVELS.get(level, esc(level))}</b></td><td class="meta">{issue_ref(issue["record"])}</td>'
            f'<td class="meta">{esc(name)}</td><td>{esc(issue["message"])}</td></tr>')

    def plural(n, one, many):
        return f"{n} {one if n == 1 else many}"

    check_rows = []
    for name in [c[0] for c in CHECKS] + (["Otras incidencias"] if by_check["Otras incidencias"] else []):
        found = by_check[name]
        result = " · ".join(filter(None, [found["error"] and plural(found["error"], "error", "errores"),
                                          found["warning"] and plural(found["warning"], "advertencia", "advertencias")]))
        action = f'<button type="button" data-check="{esc(name)}">Ver incidencias</button>' if result else ""
        check_rows.append(f'<tr><td>{esc(name)}</td><td class="{"bad" if found["error"] else ""}">'
                          f'{result or "Sin incidencias"}</td><td>{action}</td></tr>')
    totals = f'{plural(levels["error"], "error", "errores")} · {plural(levels["warning"], "advertencia", "advertencias")}'

    current = {t: list(dict.fromkeys(k for k in (row_key(t, row) for row in reg.rows[t])
                                     if k in anchors and reg.phase(k) == "vigente")) for t in STATES}
    req_now, dec_now = current["requirements"], current["decisions"]
    working = [k for k in dec_now if nodes[k][1]["implementation_status"] in {"Partial", "Implemented"}]
    gaps = [
        ("Requisitos vigentes sin decisión que los satisfaga", [k for k in req_now if "satisfies" not in in_kinds[k]], ""),
        ("Requisitos vigentes sin cambio de origen", [k for k in req_now if "originates_from" not in out_kinds[k]], ""),
        ("Decisiones vigentes sin requisito satisfecho", [k for k in dec_now if "satisfies" not in out_kinds[k]],
         "Puede ser legítimo en decisiones de arquitectura, proceso o herramientas."),
        ("Decisiones vigentes sin cambio de origen", [k for k in dec_now if "originates_from" not in out_kinds[k]], ""),
        ("Decisiones implementadas total o parcialmente sin implemented_by",
         [k for k in working if "implemented_by" not in out_kinds[k]], ""),
        ("Decisiones implementadas total o parcialmente sin verified_by",
         [k for k in working if "verified_by" not in out_kinds[k]], ""),
        ("Decisiones con verificación Passed o Failed sin verified_by",
         [k for k in dec_now if nodes[k][1]["verification_status"] in {"Passed", "Failed"} and "verified_by" not in out_kinds[k]],
         "La evidencia de ejecución puede citar archivos, pero no consta la relación con la prueba."),
    ]
    coverage = ['<p class="note">Describe solo relaciones registradas en <code>relations.csv</code> entre registros '
                'vigentes. Un hueco indica que algo no consta, no que falte en el proyecto, y puede ser legítimo. '
                'Nada de esta vista mide el cumplimiento de los requisitos.</p><h3>Huecos registrados</h3>']
    for title, keys, note in gaps:
        coverage.append(f"<h4>{esc(title)} <small>({len(keys)})</small></h4>" + (f'<p class="note">{note}</p>' if note and keys else ""))
        coverage.append('<div class="wrap"><table class="rel"><tbody>' + "".join(
            f"<tr><td>{ref(k)}</td><td>{esc(title_of(k))}</td><td>{state_of(k)}</td></tr>" for k in keys)
            + "</tbody></table></div>" if keys else '<p class="note">Ninguno.</p>')
    coverage.append(f"<h4>Menciones de IDs en el texto sin relación registrada <small>({len(all_mentions)})</small></h4>")
    coverage.append('<p class="note">IDs citados literalmente en campos de texto sin ninguna relación entre ambos registros. '
                    'No son relaciones.</p><div class="wrap"><table class="rel"><thead><tr><th>Registro</th><th>Menciona</th>'
                    '</tr></thead><tbody>' + "".join(f"<tr><td>{ref(k)}</td><td>{mention_ref(m)}</td></tr>" for k, m in all_mentions)
                    + "</tbody></table></div>" if all_mentions else '<p class="note">Ninguna.</p>')
    satisfied = {(r["source"], r["target"]) for r in relations if r["relation"] == "satisfies"}
    outside = sum(1 for d, q in satisfied if d not in dec_now or q not in req_now)
    coverage.append('<h3>Matriz de requisitos y decisiones</h3><p class="note">Relaciones <code>satisfies</code> entre '
                    'requisitos vigentes (filas) y decisiones vigentes (columnas)'
                    + (f". {plural(outside, 'relación afecta', 'relaciones afectan')} a registros no vigentes y se "
                       "consulta en el detalle." if outside else ".") + "</p>")
    if req_now and dec_now:
        cols = [sum((d, q) in satisfied for q in req_now) for d in dec_now]
        head = "".join(f'<th class="v" scope="col">{ref(d)}</th>' for d in dec_now)
        body_rows = []
        for q in req_now:
            cells = "".join(f'<td class="hit"><a href="#{anchors[d]}" aria-label="{esc(d)} satisface {esc(q)}" '
                            f'title="{esc(d)} satisface {esc(q)}">●</a></td>' if (d, q) in satisfied else "<td></td>"
                            for d in dec_now)
            total = sum((d, q) in satisfied for d in dec_now)
            body_rows.append(f'<tr><th scope="row">{ref(q)}<span class="sub">{esc(title_of(q))}</span></th>{cells}<td>{total}</td></tr>')
        coverage.append(f'<div class="wrap"><table class="matrix"><thead><tr><th scope="col">Requisito</th>{head}'
                        f'<th scope="col">Total</th></tr></thead><tbody>{"".join(body_rows)}</tbody><tfoot><tr><th scope="row">Total</th>'
                        + "".join(f"<td>{n}</td>" for n in cols) + "<td></td></tr></tfoot></table></div>")
    else:
        coverage.append('<p class="note">Sin requisitos o decisiones vigentes.</p>')
    linked = defaultdict(lambda: {"implemented_by": set(), "verified_by": set()})
    for r in relations:
        if r["relation"] in FILES:
            linked[r["target"]][r["relation"]].add(r["source"])
    fingerprinted = defaultdict(set)
    for row in reg.rows["decisions"]:
        try:
            data = json.loads(row["verification_evidence"])
        except (ValueError, RecursionError):
            continue
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            for path in data["files"]:
                fingerprinted[str(path)].add(row["id"])
    paths = sorted(set(linked) | set(fingerprinted), key=lambda f: (PurePosixPath(f).parent.as_posix(), f))
    coverage.append('<h3>Archivos</h3><p class="note">Archivos enlazados con <code>implemented_by</code> o '
                    '<code>verified_by</code>, agrupados por directorio. La última columna procede de las huellas de '
                    '<code>verification_evidence</code> y no es una relación.</p>')
    if paths:
        ids = lambda keys: ", ".join(ref(k) for k in sorted(keys)) or '<span class="absent">—</span>'
        file_rows, folder = [], None
        for path in paths:
            parent = PurePosixPath(path).parent.as_posix()
            if parent != folder:
                folder = parent
                label = "Raíz del repositorio" if parent == "." else parent + "/"
                file_rows.append(f'<tr><th colspan="5" scope="colgroup">{esc(label)}</th></tr>')
            file_rows.append(f'<tr><td><code>{esc(path)}</code></td><td class="meta">{esc(FILE_STATES[file_state(path)])}</td>'
                             f'<td>{ids(linked[path]["implemented_by"])}</td><td>{ids(linked[path]["verified_by"])}</td>'
                             f'<td>{ids(fingerprinted[path])}</td></tr>')
        coverage.append('<div class="wrap"><table class="rel files-index"><thead><tr><th>Archivo</th><th>Estado</th>'
                        '<th>Implementado por</th><th>Verificado por</th><th>En huellas de evidencia</th></tr></thead>'
                        f'<tbody>{"".join(file_rows)}</tbody></table></div>')
    else:
        coverage.append('<p class="note">Sin archivos enlazados.</p>')

    def table_html(head, rows, empty="Sin registros."):
        if not rows:
            return f"<p>{empty}</p>"
        cells = "".join(f"<th>{h}</th>" for h in head)
        return (f'<div class="wrap"><table class="list"><thead><tr>{cells}</tr></thead><tbody>{"".join(rows)}'
                f'</tbody></table></div><p class="none note" hidden>Ninguna fila coincide con la búsqueda y los filtros.</p>')

    views = {
        "requirements": ({"status": "Estado", "kind": "Tipo", "phase": "Vigencia", "areas": "Archivos en"}, "", table_html(
            ["ID", "Título", "Tipo", "Estado", "Vínculos"], lists["requirements"])),
        "decisions": ({"status": "Estado", "kind": "Verificación", "phase": "Vigencia", "areas": "Archivos en"}, "", table_html(
            ["ID", "Título", "Estado", "Aprobación", "Implementación", "Verificación"], lists["decisions"])),
        "changes": ({"status": "Estado", "phase": "Vigencia"}, "", table_html(
            ["ID", "Petición original (extracto)", "Fecha y autor", "Estado", "Vínculos"], lists["changes"])),
        "relations": ({"status": "Comprobación", "kind": "Relación", "phase": "Vigencia del origen"},
                      '<p class="note">Relaciones tal como constan en <code>relations.csv</code>, en el orden del archivo. '
                      'No se infieren vínculos. La columna Comprobación indica si cada extremo existe en los CSV o en '
                      'el árbol de archivos actual.</p>',
                      table_html(["Origen", "Relación", "Destino", "Comprobación"], relation_rows)),
        "coverage": ({}, "", "".join(coverage)),
        "integrity": ({"status": "Nivel", "kind": "Comprobación"},
                      f'<p><b>{totals}</b> en los CSV de esta instantánea.</p><p class="note">Estas comprobaciones '
                      'verifican la estructura y la coherencia de los registros. No demuestran que el software cumpla '
                      'los requisitos ni miden la corrección semántica o la cobertura. Reprodúcelas con '
                      '<code>csd check</code> o <code>python3 .csd/csd.py check</code>.</p>'
                      '<h3>Comprobaciones ejecutadas</h3><div class="wrap"><table class="checks rel"><thead><tr>'
                      '<th>Comprobación</th><th>Resultado</th><th><span class="sr">Acción</span></th></tr></thead><tbody>'
                      + "".join(check_rows) + '</tbody></table></div><h3>No ejecutadas al generar esta página</h3>'
                      '<ul class="note"><li>Comparación con un commit anterior (<code>check --against REF</code>): '
                      'detecta registros, relaciones o contenido histórico alterados. Ejecútala desde la terminal.</li>'
                      '<li>Corrección semántica de los registros, autenticidad de las aprobaciones y cumplimiento real '
                      'de los requisitos: requieren revisión humana.</li></ul><h3 id="issues">Incidencias</h3>',
                      table_html(["Nivel", "Registro", "Comprobación", "Mensaje"], issue_rows,
                                 "Sin incidencias estructurales.")),
    }
    content = []
    for index, (name, (labels, intro, body)) in enumerate(views.items()):
        data = "".join(f' data-{k}-label="{esc(v)}"' for k, v in labels.items())
        static = " data-static" if name == "coverage" else ""
        content.append(f'<section id="{name}"{data}{static}{" hidden" if index else ""}><h2 class="sr">{VIEWS[name]}</h2>'
                       f"{intro}{body}</section>")
    tabs = "".join(f'<a href="#{name}">{label}<span class="count"></span></a>' for name, label in VIEWS.items())
    oid, tree = snapshot_ref(reg.root)
    short = oid[:12] if re.fullmatch(r"[0-9a-f]{40,64}", oid) else oid
    now = datetime.now(timezone.utc)
    sources = "<br>".join(f"<code>.csd/{t}.csv</code> · {plural(len(reg.rows[t]), 'fila', 'filas')}" for t in SCHEMA)
    provenance = facts([
        ("Repositorio", esc(reg.root.name)), ("Commit (HEAD)", f"<code>{esc(oid)}</code>"),
        ("Estado del árbol", esc(tree) + "<br><small>Los datos se leen del árbol de trabajo al generar la página. "
                                         "Con cambios locales pueden diferir del commit.</small>"),
        ("Generada", f'<code>{now.isoformat(timespec="seconds")}</code>'), ("Fuentes", sources),
        ("Integridad", f'<a href="#integrity">{totals}</a>'),
        ("Comparación histórica", "No ejecutada (<code>check --against REF</code>)")])
    signature = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()
    document = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{signature}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>CSD Explorer · {esc(reg.root.name)}</title><style>{CSS}</style>
<noscript><style>main>section[hidden],#detail article[hidden]{{display:block!important}}</style></noscript></head>
<body data-tab="requirements"><header class="top"><h1>CSD Explorer<span class="repo"> · {esc(reg.root.name)}</span></h1>
<details class="prov"><summary>Instantánea de solo lectura · commit <code>{esc(short)}</code> · {esc(tree)} · generada {now.strftime('%Y-%m-%d %H:%M')} UTC</summary>{provenance}</details></header>
<nav class="tabs" aria-label="Vistas">{tabs}</nav>
<div class="toolbar" role="search"><label class="grow"><span>Buscar por ID o contenido</span><input id="search" type="search" autocomplete="off" aria-describedby="hint"></label>
<label><span>Estado</span><select id="status"></select></label><label><span>Tipo</span><select id="kind"></select></label>
<label><span>Vigencia</span><select id="phase"></select></label><label><span>Archivos en</span><select id="areas"></select></label>
<button id="reset" type="button" hidden>Quitar filtros</button>
<p id="hint" class="hint">Intro abre el registro si escribes un ID exacto, como REQ-008. La tecla / lleva a la búsqueda.</p>
<p id="results" aria-live="polite"></p><p id="stray" hidden>El registro abierto no coincide con la búsqueda o los filtros actuales.</p></div>
<div class="workspace"><main>{''.join(content)}</main><aside id="detail" aria-label="Detalle del registro">
<p id="placeholder" class="note">Selecciona un registro para ver su contenido íntegro, su trazabilidad y sus incidencias.</p>
{''.join(articles)}</aside></div><script>{JS}</script></body></html>"""
    dest = reg.root / ".csd" / "explorer.html"
    atomic_write(dest, document.encode())
    return dest


def nonnegative(value):
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("Debe ser un entero no negativo.")
    return n


def main():
    parser = argparse.ArgumentParser(description="CSD v0.1 · registro local de decisiones")
    commands = parser.add_subparsers(dest="command", required=True, title="Comandos")
    commands.add_parser("init", help="Instalar en una raíz Git").add_argument(
        "destination", help="Ruta a la raíz del repositorio Git de destino")
    for name, desc in [("query", "Buscar registros"), ("show", "Leer un registro"),
                       ("impact", "Recorrer relaciones"), ("check", "Validar integridad"),
                       ("render", "Generar HTML"), ("open", "Generar y abrir HTML")]:
        cmd = commands.add_parser(name, help=desc, description=desc)
        if name in {"query", "show", "impact", "check"}:
            cmd.add_argument("--json", action="store_true", help="Emitir el resultado en JSON")
        if name == "check":
            cmd.add_argument("--against", metavar="REF", help="Comparar con un commit Git anterior")
        if name in {"query", "show", "impact"}:
            cmd.add_argument("--history", action="store_true", help="Incluir propuestas e histórico")
            cmd.add_argument("--limit", type=nonnegative, default=20, help="Máximo de resultados (por defecto: 20)")
            cmd.add_argument("--offset", type=nonnegative, default=0, help="Resultados que omitir al inicio (por defecto: 0)")
        if name in {"show", "impact"}:
            cmd.add_argument("identifier", help="ID del registro, por ejemplo DEC-001 o REQ-001@1")
        if name == "impact":
            cmd.add_argument("--depth", type=nonnegative, default=2, help="Profundidad del recorrido (por defecto: 2)")
        if name == "query":
            cmd.add_argument("--text", help="Texto contenido (sin distinguir mayúsculas)")
            cmd.add_argument("--status", action="append", help="Estado explícito (repetible)")
            cmd.add_argument("--id", action="append", help="ID o prefijo (repetible)")
    help_cmd = commands.add_parser("help", help="Ver todos los comandos o la ayuda de uno")
    help_cmd.add_argument("topic", nargs="?", choices=commands.choices, metavar="COMANDO",
                          help="Comando que quieres consultar, por ejemplo impact")
    args = parser.parse_args()
    if args.command == "help":
        commands.choices.get(args.topic, parser).print_help()
        return 0
    if args.command == "init":
        install(args.destination)
        return 0
    folder = Path(__file__).resolve().parent
    root = folder.parent if folder.name == ".csd" else Path.cwd().resolve()
    reg = Registry(root)
    if args.command in {"query", "show", "impact"}:
        if reg.issues:
            raise Problem("Los CSV tienen errores de lectura o IDs duplicados. Ejecuta check.")
        result = query(reg, args) if args.command == "query" else retrieve(reg, args)
        print_result(result, args.json)
    else:
        validate(reg)
        if args.command == "check":
            commit = compare(reg, args.against) if args.against else None
            counts = Counter(i["level"] for i in reg.issues)
            print_result({"against": commit, "errors": counts["error"], "warnings": counts["warning"],
                          "issues": reg.issues}, args.json)
            return int(bool(counts["error"]))
        dest = render(reg)
        print(dest)
        if args.command == "open" and not webbrowser.open(dest.as_uri()):
            raise Problem(f"No se pudo abrir el navegador. Abre {dest} manualmente.")
    return 0


if __name__ == "__main__":
    for output in (sys.stdout, sys.stderr):
        output.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        sys.exit(main())
    except (Problem, OSError, UnicodeError, csv.Error) as exc:
        print(f"CSD: {exc}", file=sys.stderr)
        sys.exit(2)
