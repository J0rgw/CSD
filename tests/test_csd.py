import csv
import hashlib
import html
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

import csd


SOURCE = Path(__file__).resolve().parents[1]
FIXTURES = SOURCE / "tests" / "fixtures"
UNSATISFIED = {"level": "warning", "record": "REQ-002@1", "message": "Requisito vigente sin decisión que lo satisfaga."}


class ParseHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []
        self.words = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.words.append(data)


class CSDTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo con espacio"
        self.root.mkdir()
        self.folder = self.root / ".csd"
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.PIPE).decode().strip()

    def cli(self, *args, code=0, script=None):
        engine = script or self.folder / "csd.py"
        result = subprocess.run([sys.executable, "-B", str(engine), *args], cwd=self.temp.name,
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout if result.stdout else result.stderr

    def install(self):
        return self.cli("init", str(self.root), script=SOURCE / "csd.py")

    def seed(self):
        self.install()
        for f in FIXTURES.glob("*.csv"):
            shutil.copyfile(f, self.folder / f.name)
        for name in ("src/reader.py", "tests/test_reader.py"):
            path = self.root / name
            path.parent.mkdir()
            path.write_text("# fixture\n", encoding="utf-8")

    def read(self, name):
        with (self.folder / (name + ".csv")).open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def write(self, name, rows):
        with (self.folder / (name + ".csv")).open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, csd.SCHEMA[name])
            w.writeheader()
            w.writerows(rows)

    def check(self, *args, code=0):
        return json.loads(self.cli("check", "--json", *args, code=code))

    def result(self, *args):
        return json.loads(self.cli(*args, "--json"))

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture de base")
        return self.git("rev-parse", "HEAD")

    def test_install_preserves_bytes_and_is_idempotent(self):
        agents = self.root / "AGENTS.md"
        original = b"\xef\xbb\xbf# Instrucciones\r\nSin salto final"
        agents.write_bytes(original)
        self.seed()
        paths = [agents, *self.folder.iterdir()]
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}
        self.assertIn("archivos escritos: 0", self.install())
        self.assertTrue(agents.read_bytes().startswith(original))
        self.assertEqual(agents.read_bytes().count(csd.BEGIN.encode()), 1)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in paths})
        self.assertEqual(self.check()["errors"], 0)

    def test_help_before_init(self):
        script = SOURCE / "csd.py"
        overview = self.cli("help", script=script)
        self.assertEqual(overview, self.cli("--help", script=script))
        for topic in ("init", "query", "show", "impact", "check", "render", "open", "help"):
            with self.subTest(topic=topic):
                self.assertIn(topic, overview)
                self.assertEqual(self.cli("help", topic, script=script), self.cli(topic, "--help", script=script))
        self.assertIn("desconocido", self.cli("help", "desconocido", script=script, code=2))

    def test_update_replaces_engine_only(self):
        self.seed()
        engine = self.folder / "csd.py"
        engine.write_bytes(b"# version anterior\r\nprint(1)\r\n")
        csvs = {p: p.read_bytes() for p in self.folder.glob("*.csv")}
        agents = (self.root / "AGENTS.md").read_bytes()
        self.assertIn("init --update", self.cli("init", str(self.root), script=SOURCE / "csd.py", code=2))
        self.assertIn("archivos escritos: 1", self.cli("init", str(self.root), "--update", script=SOURCE / "csd.py"))
        self.assertEqual(engine.read_bytes(), (SOURCE / "csd.py").read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(csvs, {p: p.read_bytes() for p in self.folder.glob("*.csv")})
        self.assertEqual(agents, (self.root / "AGENTS.md").read_bytes())
        self.assertIn("archivos escritos: 0", self.cli("init", str(self.root), "--update", script=SOURCE / "csd.py"))
        self.assertEqual(self.check()["errors"], 0)

    def test_install_preflight(self):
        agents = self.root / "AGENTS.md"
        agents.write_text(csd.BEGIN)
        self.cli("init", str(self.root), script=SOURCE / "csd.py", code=2)
        self.assertFalse(self.folder.exists())
        agents.write_text("contenido")
        self.folder.mkdir()
        existing = self.folder / "changes.csv"
        existing.write_bytes(b"custom header\r\n")
        self.cli("init", str(self.root), script=SOURCE / "csd.py", code=2)
        self.assertEqual(list(self.folder.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"custom header\r\n")
        self.assertEqual(agents.read_text(), "contenido")

    def test_empty_standalone(self):
        self.install()
        self.assertEqual(self.result("query")["records"], [])
        self.assertEqual(self.check()["issues"], [])
        self.cli("render")
        page = (self.folder / "explorer.html").read_text(encoding="utf-8")
        self.assertIn("Sin registros.", page)
        self.assertNotIn("DEC-001", page)
        self.assertIn("sin commit disponible", page)
        self.assertIn("0", self.cli("init", str(self.root)))

    def test_csv_and_current_requirement(self):
        self.seed()
        detail = self.result("show", "REQ-001")["record"]
        self.assertEqual(detail["key"], "REQ-001@1")
        self.assertEqual(detail["description"], self.read("requirements")[0]["description"])
        self.assertEqual(detail["description"].splitlines(), ["Conservar acentos, comas y", "saltos de línea."])
        self.assertEqual(self.result("query", "--text", "ACENTOS", "--id", "req")["records"][0]["id"], "REQ-001@1")
        rows = self.read("requirements")
        rows[1]["status"] = "Rejected"
        self.write("requirements", rows)
        self.assertEqual(self.result("show", "REQ-001")["record"]["version"], "1")
        rows.append(dict(rows[0], version="3", status="Retired"))
        self.write("requirements", rows)
        self.assertEqual(self.check()["errors"], 0)
        self.assertEqual(self.result("query", "--id", "REQ-001")["records"], [])
        self.cli("show", "REQ-001", code=2)
        self.assertEqual(self.result("show", "REQ-001@1")["record"]["phase"], "histórica")
        rows.append(dict(rows[0], version="4", status="Accepted"))
        self.write("requirements", rows)
        self.assertEqual(self.result("show", "REQ-001")["record"]["version"], "4")

    def test_query_pagination_and_impact(self):
        self.seed()
        result = self.result("query", "--limit", "1")
        self.assertTrue(result["page"]["truncated"])
        self.assertEqual(result["excluded_by_scope"], 2)
        self.assertIn("depends_on", result["omitted_relations"])
        self.assertNotEqual(result["records"], self.result("query", "--offset", "1", "--limit", "1")["records"])
        self.assertEqual(len(self.result("query", "--status", "Proposed")["records"]), 2)
        one = self.result("impact", "CHG-001", "--depth", "1")
        self.assertEqual(len(one["relations"]), 1)
        self.assertGreater(one["depth_boundary"], 0)
        two = self.result("impact", "CHG-001", "--depth", "2", "--history")
        self.assertTrue(any(e["relation"] == "supersedes" for e in two["relations"]))
        limited = self.result("impact", "CHG-001", "--depth", "2", "--history", "--limit", "1")
        self.assertTrue(limited["page"]["truncated"])
        self.assertEqual(two["relations"][:1], limited["relations"])
        zero = self.result("impact", "DEC-001", "--depth", "0")
        self.assertEqual(zero["relations"], [])
        self.assertEqual(zero["depth_boundary"], 6)
        detail = self.result("show", "DEC-001")
        self.assertEqual(detail["omitted_relations"], {"supersedes": 1})
        self.assertEqual(len(self.result("show", "DEC-001", "--history")["relations"]), 6)
        self.cli("show", "REQ", code=2)
        self.cli("query", "--limit", "-1", code=2)

    def test_substitution_and_retirement(self):
        self.seed()
        base = self.commit()
        rows = self.read("decisions")
        rows[0]["status"] = "Superseded"
        self.write("decisions", rows)
        self.assertGreater(self.check(code=1)["errors"], 0)
        self.assertEqual(self.result("show", "DEC-001")["record"]["phase"], "vigente")
        receipt = dict(human="Responsable de prueba", date="2026-01-03", reference="acta de fixture B")
        rows[1].update(status="Accepted", approval_status="Approved", approval_evidence=json.dumps(receipt))
        self.write("decisions", rows)
        self.assertEqual(self.check("--against", base)["errors"], 0)
        self.assertEqual(self.result("query", "--id", "DEC")["records"][0]["id"], "DEC-002")
        self.assertIn("DEC-001", {r["target"] for r in self.result("show", "DEC-002")["relations"]})
        rows[1]["status"] = "Retired"
        self.write("decisions", rows)
        self.assertEqual(self.check("--against", base)["errors"], 0)
        self.assertEqual(self.result("query", "--id", "DEC")["records"], [])
        (self.root / "src/reader.py").unlink()
        self.assertIn("Archivo histórico ausente: src/reader.py",
                      [i["message"] for i in self.check()["issues"] if i["level"] == "warning"])

    def test_approval_and_incompatible_states(self):
        self.seed()
        rows = self.read("decisions")
        rows[1].update(implementation_status="Partial", verification_status="Passed")
        rows[0].update(approval_evidence="")
        self.write("decisions", rows)
        report = self.check(code=1)
        self.assertGreaterEqual(report["errors"], 4)
        self.assertEqual(self.result("show", "DEC-001")["record"]["phase"], "indeterminada")
        rows[1]["status"] = "Accepted"
        self.write("decisions", rows)
        self.assertIn("aprobación resuelta", str(self.check(code=1)))

    def test_unattributed_approval_is_invalid(self):
        self.seed()
        rows = self.read("decisions")
        rows[0]["approval_evidence"] = "aprobado"
        self.write("decisions", rows)
        self.assertIn("atribución humana", str(self.check(code=1)))
        self.assertEqual(self.result("show", "DEC-001")["record"]["phase"], "indeterminada")

    def test_structural_issues_and_cycles(self):
        self.seed()
        rows = self.read("requirements")
        rows.append(dict(rows[0], title="", status="INVALID"))
        self.write("requirements", rows)
        links = self.read("relations")
        links.extend([
            links[0], dict(source="DEC-001", relation="supersedes", target="DEC-002"),
            dict(source="REQ-001", relation="satisfies", target="CHG-001"),
            dict(source="DEC-004", relation="depends_on", target="REQ-009@1"),
            dict(source="DEC-001", relation="implemented_by", target="../exterior"),
        ])
        self.write("relations", links)
        (self.root / "src/reader.py").unlink()
        report = str(self.check(code=1))
        for word in ["duplicado", "obligatorio", "inválido", "incompatible", "inexistente", "Ciclo", "ausente", "Ruta"]:
            self.assertIn(word, report)
        self.cli("query", code=2)

    def test_history_immutable_content_and_removals(self):
        self.seed()
        base = self.commit()
        reqs = self.read("requirements")
        reqs[0]["description"] = "reescritura"
        self.write("requirements", reqs)
        rows = self.read("decisions")
        rows[0].update(decision="reemplazo silencioso", status="Retired")
        rows[1].update(title="ID reciclado")
        self.write("decisions", rows)
        self.write("changes", [])
        self.write("relations", self.read("relations")[1:])
        issues = self.check("--against", base, code=1)["issues"]
        self.assertTrue({"REQ-001@1", "DEC-001", "DEC-002", "CHG-001"} <= {i["record"] for i in issues})
        self.assertIn("Relación histórica eliminada", str(issues))
        self.cli("check", "--against", "no-existe", code=2)

    def test_history_proposal_lifecycle(self):
        self.seed()
        base = self.commit()
        reqs = self.read("requirements")
        reqs[1]["status"] = "Accepted"
        self.write("requirements", reqs)
        self.assertEqual(self.check("--against", base)["errors"], 0)
        self.assertEqual(self.result("show", "REQ-001")["record"]["version"], "2")
        reqs[1]["status"] = "Proposed"
        reqs.append(dict(reqs[1], version="3", status="Accepted"))
        self.write("requirements", reqs)
        later = self.commit()
        self.assertEqual(self.result("show", "REQ-001@2")["record"]["phase"], "histórica")
        reqs[1]["status"] = "Accepted"
        self.write("requirements", reqs)
        self.assertIn("Transición histórica inválida", str(self.check("--against", later, code=1)))

    def test_colliding_branch_allocations(self):
        self.seed()
        base = self.commit()
        self.git("checkout", "-qb", "primera")
        rows = self.read("changes")
        rows.append(dict(rows[0], id="CHG-002", original_request="Petición primera"))
        self.write("changes", rows)
        first = self.commit()
        self.git("checkout", "-qb", "segunda", base)
        rows[-1]["original_request"] = "Petición segunda"
        self.write("changes", rows)
        self.assertEqual(self.check("--against", base)["errors"], 0)
        report = self.check("--against", first, code=1)
        self.assertIn("identificador reutilizado", str(report))

    def test_git_line_endings_inside_csv_fields(self):
        self.git("config", "core.autocrlf", "true")
        self.seed()
        path = self.folder / "requirements.csv"
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        base = self.commit()
        self.assertNotIn("\r", self.git("show", base + ":.csd/requirements.csv"))
        self.assertEqual(self.check("--against", base)["errors"], 0)
        path.write_bytes(path.read_bytes().replace(b"saltos", b"cambios"))
        self.assertIn("Contenido histórico alterado", str(self.check("--against", base, code=1)))

    def test_cannot_repurpose_an_accepted_successor(self):
        self.seed()
        decisions = self.read("decisions")
        decisions[1].update(status="Accepted", approval_status="NotRequired")
        self.write("decisions", decisions)
        links = self.read("relations")
        self.write("relations", [r for r in links if r["relation"] != "supersedes"])
        base = self.commit()
        decisions[0]["status"] = "Superseded"
        self.write("decisions", decisions)
        self.write("relations", links)
        self.assertEqual(self.check()["errors"], 0)
        self.assertIn("Sustitución retroactiva", str(self.check("--against", base, code=1)))

    def test_evidence_dirty_and_stale(self):
        self.seed()
        oid = self.commit()
        src = self.root / "src/reader.py"
        src.write_bytes(b"# bytes locales\n")
        names = ["src/reader.py", "tests/test_reader.py"]
        data = dict(git=oid, dirty=True, files={n: hashlib.sha256((self.root / n).read_bytes()).hexdigest()
                                                for n in names}, command="prueba de fixture", date="2026-01-02",
                    result="Passed", reference="informe de fixture")
        rows = self.read("decisions")
        rows[0].update(verification_status="Passed", verification_evidence=json.dumps(data))
        self.write("decisions", rows)
        self.assertEqual(self.check()["issues"], [UNSATISFIED])
        self.assertIn("Coincide", self.result("show", "DEC-001")["evidence_state"])
        (self.root / names[1]).write_bytes(b"# bytes nuevos")
        self.assertIn("potencialmente obsoleta", str(self.check()))
        self.cli("render")
        self.assertIn("Potencialmente obsoleta", (self.folder / "explorer.html").read_text(encoding="utf-8"))
        del data["files"][names[0]]
        data["git"] = "a" * 40
        rows[0]["verification_evidence"] = json.dumps(data)
        self.write("decisions", rows)
        report = str(self.check())
        self.assertIn("sin huella", report)
        self.assertIn("no disponible", report)
        del data["dirty"]
        rows[0]["verification_evidence"] = json.dumps(data)
        self.write("decisions", rows)
        self.assertGreater(self.check(code=1)["errors"], 0)

    def test_real_html_and_untrusted_data(self):
        self.seed()
        oid = self.commit()
        rows = self.read("decisions")
        payload = '</script><img src=x onerror="alert(1)"> & ñ'
        rows[0]["rationale"] = payload
        self.write("decisions", rows)
        (self.root / "src/reader.py").unlink()
        self.cli("render")
        parser = ParseHTML()
        page = (self.folder / "explorer.html").read_text(encoding="utf-8")
        parser.feed(page)
        tags = [tag for tag, attrs in parser.elements]
        self.assertEqual(tags.count("script"), 1)
        self.assertNotIn("img", tags)
        self.assertIn(payload, parser.words)
        self.assertIn(oid, page)
        self.assertIn("Archivo relacionado ausente", page)
        for term in ("Histórico de sustituciones", "Dependencias", "Pendiente de verificación", "src/reader.py"):
            self.assertIn(term, page)
        ids = {a["id"] for _, a in parser.elements if "id" in a}
        for _, attrs in parser.elements:
            if "href" in attrs:
                self.assertTrue(attrs["href"].startswith("#"))
                self.assertIn(attrs["href"][1:], ids)

    def test_explorer_excerpt_and_traceability(self):
        self.seed()
        request = "Primera línea de la petición.\n" + "detalle " * 200
        changes = self.read("changes")
        changes[0]["original_request"] = request
        self.write("changes", changes)
        self.cli("render")
        page = (self.folder / "explorer.html").read_text(encoding="utf-8")
        self.assertIn("<td>Primera línea de la petición. …</td>", page)
        self.assertEqual(page.count(html.escape(request)), 1)
        start = page.index('<article id="REQ-001@1"')
        detail = page[start:page.index("</article>", start)]
        for term in ("Decisiones que lo satisfacen", 'href="#DEC-001"', 'href="#REQ-001@2"',
                     "Sin relaciones registradas: Origen"):
            self.assertIn(term, detail)
        self.assertNotIn('href="#CHG-001"', detail)

    def test_explorer_coverage_and_mentions(self):
        self.seed()
        rows = self.read("decisions")
        rows[1]["rationale"] += " Ver REQ-002, DEC-001 y REQ-404."
        self.write("decisions", rows)
        self.cli("render")
        page = (self.folder / "explorer.html").read_text(encoding="utf-8")
        coverage = page[page.index('<section id="coverage"'):page.index('<section id="integrity"')]
        gap = coverage[coverage.index("Requisitos vigentes sin decisión"):coverage.index("Requisitos vigentes sin cambio")]
        self.assertIn('href="#REQ-002@1"', gap)
        self.assertNotIn('href="#REQ-001@1"', gap)
        self.assertIn('aria-label="DEC-001 satisface REQ-001@1"', coverage)
        self.assertIn('data-areas="src|tests"', page)
        start = page.index('<article id="DEC-002"')
        detail = page[start:page.index("</article>", start)]
        mentions = detail[detail.index("IDs citados sin relación registrada"):]
        self.assertIn('href="#REQ-002@1">REQ-002</a>', mentions)
        self.assertIn("REQ-404</code> <span class=\"flag\">no consta en los CSV", mentions)
        self.assertNotIn('href="#DEC-001"', mentions)

    def test_requirement_without_decision_warns(self):
        self.seed()
        report = self.check()
        self.assertEqual(report["errors"], 0)
        self.assertEqual([i for i in report["issues"] if "sin decisión" in i["message"]], [UNSATISFIED])
        relations = self.read("relations")
        self.write("relations", relations + [{"source": "DEC-002", "relation": "satisfies", "target": "REQ-002@1"}])
        self.assertNotIn(UNSATISFIED, self.check()["issues"])
        rows = self.read("decisions")
        rows[1].update(status="Rejected", approval_status="NotRequired")
        self.write("decisions", rows)
        self.assertIn(UNSATISFIED, self.check()["issues"])

    def test_open_regenerates_before_launch(self):
        self.install()
        with patch.object(sys, "argv", ["csd.py", "open"]), patch.object(Path, "cwd", return_value=self.root), \
                patch.object(csd.webbrowser, "open", return_value=True) as browser:
            self.assertEqual(csd.main(), 0)
            target = self.folder / "explorer.html"
            self.assertTrue(target.is_file())
            browser.assert_called_once_with(target.resolve().as_uri())

    def test_malformed_csv_and_version_numbers(self):
        self.seed()
        csv_path = self.folder / "decisions.csv"
        with csv_path.open("a", encoding="utf-8") as f:
            f.write('malformado\n"sin cierre\n')
        self.assertGreaterEqual(self.check(code=1)["errors"], 2)
        reqs = self.read("requirements")
        reqs[0].update(id="REQ-0001", version="01")
        self.write("requirements", reqs)
        report = str(self.check(code=1))
        self.assertIn("ID no canónico", report)
        self.assertIn("Versiones no consecutivas", report)


if __name__ == "__main__":
    unittest.main()
