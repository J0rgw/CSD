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


LABELS = {
    "requirements": "Requisitos", "decisions": "Decisiones", "changes": "Cambios",
    "relations": "Relaciones", "integrity": "Integridad",
    "id": "Identificador", "version": "Versión", "title": "Título",
    "description": "Descripción", "type": "Tipo", "origin": "Origen", "status": "Estado",
    "acceptance_criteria": "Criterios de aceptación", "decision": "Decisión",
    "rationale": "Justificación", "alternatives": "Alternativas", "author": "Autor",
    "approval_status": "Aprobación", "approval_evidence": "Evidencia de aprobación",
    "implementation_status": "Implementación", "verification_status": "Verificación",
    "verification_evidence": "Evidencia de ejecución", "date": "Fecha",
    "original_request": "Petición original",
}
CSS = """
:root{font:15px/1.5 system-ui,sans-serif;color:#20292e;background:#fafbfb}
*{box-sizing:border-box}body{max-width:80rem;margin:auto;padding:1.5rem 3vw}
header,section{border-bottom:1px solid #cbd4d6}header{padding-bottom:1rem}
h1{margin:0;font-size:1.7rem}h2{font-size:1.25rem}h3{font-size:1rem}
.meta,small{color:#42585b}.meta{font:0.85rem/1.6 ui-monospace,monospace;overflow-wrap:anywhere}
nav,.filters{display:flex;gap:.5rem;flex-wrap:wrap}nav{padding:1rem 0;border-bottom:1px solid #cbd4d6}
button,input,select{font:inherit;color:inherit;border:1px solid #a9b9bc;background:white;border-radius:4px;padding:.35rem .65rem}
button,summary{cursor:pointer}button[aria-pressed=true]{background:#174b4b;color:white}.filters{padding:1rem 0;align-items:end}
label{display:grid;font-size:.85rem;gap:.2rem}input{width:min(24rem,80vw)}
section{padding-bottom:1rem}[hidden]{display:none!important}
details,.line{border-top:1px solid #d9dfe0;background:white;padding:.55rem .8rem}
summary{overflow-wrap:anywhere}summary code{margin:0 .6rem}summary small{margin-left:.65rem}
code{font:0.9em ui-monospace,monospace;color:#15595b}a{color:#075c6b}a:focus-visible,button:focus-visible,summary:focus-visible{outline:3px solid #13808f}
dl{display:grid;grid-template-columns:minmax(9rem,13rem) minmax(0,1fr);gap:.3rem 1rem;margin:1rem 0}
dt{color:#495d60}dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.line,li{overflow-wrap:anywhere}.error{border-left:3px solid #ad3232}.warning{border-left:3px solid #ad740f}
@media(max-width:600px){dl{display:block}dt{margin-top:.6rem}body{padding:1rem}.filters input{width:80vw}}
"""
JS = """
const sections = [...document.querySelectorAll('main section')];
const buttons = [...document.querySelectorAll('nav button')];
const search = document.getElementById('search'), statusBox = document.getElementById('status');
const phaseBox = document.getElementById('phase'), info = document.getElementById('results');
let active = sections[0];
function filter() {
  const term = search.value.toLocaleLowerCase();
  const rows = [...active.querySelectorAll('[data-item]')];
  let count = 0;
  for (const row of rows) {
    row.hidden = !(row.textContent.toLocaleLowerCase().includes(term)
       && (!statusBox.value || statusBox.value === row.dataset.status)
       && (!phaseBox.value || phaseBox.value === row.dataset.phase));
    if (!row.hidden) count++;
  }
  info.textContent = count + ' de ' + rows.length + ' registros';
}
function activate(section) {
  active = section;
  for (const s of sections) s.hidden = s !== active;
  for (const b of buttons) b.setAttribute('aria-pressed', String(b.dataset.tab === active.id));
  const rows = [...active.querySelectorAll('[data-item]')];
  const statuses = [...new Set(rows.map(r => r.dataset.status).filter(Boolean))].sort();
  statusBox.replaceChildren(new Option('Todos',''), ...statuses.map(s => new Option(s,s)));
  phaseBox.value = ''; filter();
}
function follow() {
  const target = document.getElementById(location.hash.slice(1));
  if (!target || !target.matches('details[data-item]')) return;
  search.value = ''; activate(target.closest('section')); target.open = true;
  target.scrollIntoView(); target.querySelector('summary').focus();
}
for (const b of buttons) b.addEventListener('click', () => activate(document.getElementById(b.dataset.tab)));
for (const control of [search,statusBox,phaseBox]) control.addEventListener('input', filter);
document.addEventListener('click', e => {
  const a = e.target.closest('a[href^="#"]');
  if (a && location.hash === a.hash) { e.preventDefault(); follow(); }
});
window.addEventListener('hashchange', follow); activate(active); follow();
"""


def snapshot_ref(root):
    try:
        oid = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    except Problem:
        oid = "sin commit disponible"
    try:
        dirty = git(root, "status", "--porcelain", "--untracked-files=normal", "--", ".",
                    ":(exclude).csd/explorer.html")
        return oid + (" · con cambios locales" if dirty else " · árbol limpio")
    except Problem:
        return oid + " · estado del árbol desconocido"


def render(reg):
    import base64
    esc = html.escape
    anchors = {k: f"record-{i}" for i, k in enumerate(sorted(reg.nodes))}
    sections = {table: [] for table in [*SCHEMA, "integrity"]}

    def link(key):
        label = esc(key)
        if key in anchors:
            return f'<a href="#{anchors[key]}">{label}</a>'
        return f"<code>{label}</code>"

    def edge(r):
        src = link(r["source"]) + f' <small>({reg.phase(r["source"])})</small>'
        dst = (esc(r["target"]) if r["relation"] in FILES else
               link(r["target"]) + f' <small>({reg.phase(r["target"])})</small>')
        return f'{src} → <code>{esc(r["relation"])}</code> → {dst}'

    def attrs(status, phase):
        return f'data-item data-status="{esc(status)}" data-phase="{esc(phase)}"'

    for table in STATES:
        for row in reg.rows[table]:
            key = row_key(table, row)
            phase = reg.phase(key)
            title = row.get("title", row.get("original_request", ""))
            parts = [f'<details id="{anchors[key]}" {attrs(row["status"], phase)}><summary>'
                     f'<code>{esc(key)}</code>{esc(title)} <small>{esc(row["status"])} · {phase}</small></summary><dl>']
            for name, value in row.items():
                absent = "Ausente" if name.endswith("_evidence") else "Sin registrar"
                parts.append(f"<dt>{LABELS[name]}</dt><dd>{esc(value) or absent}</dd>")
            if key in reg.evidence:
                parts.append(f"<dt>Vigencia de evidencia</dt><dd>{esc(reg.evidence[key])}</dd>")
            parts.append("</dl>")
            if table == "requirements":
                versions = sorted(reg.versions[row["id"]], key=version)
                parts.append("<h3>Versiones</h3>" + " · ".join(link(row_key(table, v)) for v in versions))
            grouped = defaultdict(list)
            for i in sorted(set(reg.adj[key]), key=lambda n: rel_order(reg, n)):
                r = reg.rows["relations"][i]
                group = {"supersedes": "Histórico de sustituciones", "depends_on": "Dependencias"}.get(r["relation"], "Relaciones")
                grouped[group].append("<li>" + edge(r) + "</li>")
            for group, entries in grouped.items():
                parts.extend([f"<h3>{group}</h3><ul>", *entries, "</ul>"])
            sections[table].append("".join(parts) + "</details>")
    for r in reg.rows["relations"]:
        phase = reg.phase(r["source"])
        sections["relations"].append(f'<div class="line" {attrs(r["relation"], phase)}>{edge(r)}</div>')
    for issue in reg.issues:
        level = issue["level"]
        label = "Error" if level == "error" else "Advertencia"
        sections["integrity"].append(f'<div class="line {level}" {attrs(label, "")}><b>{label}</b> '
                                     f'{link(issue["record"])} · {esc(issue["message"])}</div>')
    nav = "".join(f'<button data-tab="{s}">{LABELS[s]}</button>' for s in sections)
    content = []
    for name, lines in sections.items():
        empty = "Sin incidencias estructurales." if name == "integrity" else "Sin registros."
        note = ("<p>Controles estructurales de esta instantánea. Para contrastar el histórico, "
                "ejecuta <code>check --against REF</code>.</p>") if name == "integrity" else ""
        content.append(f'<section id="{name}"><h2>{LABELS[name]}</h2>{note}' + ("".join(lines) or f"<p>{empty}</p>") + "</section>")
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    signature = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()
    document = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{signature}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>CSD Explorer</title><style>{CSS}</style></head>
<body><header><h1>CSD Explorer</h1><div class="meta">Instantánea de solo lectura · {generated}<br>Git · {esc(snapshot_ref(reg.root))}</div></header>
<nav aria-label="Registros">{nav}</nav><div class="filters"><label>Buscar por ID o contenido<input id="search" type="search"></label>
<label>Estado o tipo<select id="status"><option>Todos</option></select></label><label>Vigencia<select id="phase">
<option value="">Todas</option><option>vigente</option><option>propuesta</option><option>histórica</option><option>indeterminada</option></select></label>
<small id="results" aria-live="polite"></small></div><main>{''.join(content)}</main><script>{JS}</script></body></html>"""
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
