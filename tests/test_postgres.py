import sys

import pytest
from pglast import parse_sql

from mutator.cli import run
from mutator.coverage import covered_lines
from mutator.functions import sites_in_file
from mutator.sites import apply_site, discover_raw


def test_sql_expressions_skip_non_operators_and_literals():
    sql = """-- проверка 1
CREATE OR REPLACE VIEW app.v AS SELECT *, count(*) FROM t
 WHERE a BETWEEN 0 AND 1 AND b <> 'a + 1';
UPDATE t SET x = x * 2 WHERE y = true OR z != 4;"""
    sites = discover_raw(sql, "sql", "db.sql")
    assert [s.original for s in sites] == ["0", "1", "AND", "<>", "*", "=", "true", "OR", "!="]
    for s in sites:
        assert sql.encode()[s.start:s.end].decode() == s.original
        parse_sql(apply_site(sql, s.start, s.end, s.mutant))


@pytest.mark.parametrize("ext", ["sql", "psql", "pgsql"])
def test_postgres_ownership_and_bodies(tmp_path, ext):
    sql = """CREATE OR REPLACE FUNCTION app.positive(x int) RETURNS boolean
LANGUAGE sql AS $fn$ SELECT x > 0 $fn$;
CREATE PROCEDURE app.bump(x int) LANGUAGE plpgsql AS $$
BEGIN x = x + 1; IF x = 2 THEN RAISE NOTICE '0'; END IF; END $$;
DO $$ BEGIN PERFORM 1; END $$;
SELECT false;"""
    key = "db/logic." + ext
    sites = sites_in_file(sql, tmp_path / key, tmp_path, key)
    assert [(s.namespace, s.name, s.original) for s in sites] == [
        ("app", "positive", ">"), ("app", "positive", "0"),
        ("app", "bump", "+"), ("app", "bump", "1"), ("app", "bump", "="),
        ("db.logic", "DO#3", "1"), ("db.logic", "SELECT#4", "false")]


def test_sql_scan_and_execution(tmp_path, capsys):
    sql = "SELECT x > 0 FROM t;"
    path = tmp_path / "demo.sql"
    path.write_text(sql)
    args = ["--root", str(tmp_path), "demo.sql"]
    assert run(args + ["--scan"]) == 0
    assert "2 mutation sites" in capsys.readouterr().out
    assert run(args) == 1
    assert "--test-command" in capsys.readouterr().err
    assert not (tmp_path / ".metrics").exists()
    (tmp_path / "check.py").write_text(
        "from pathlib import Path\nassert ' > ' in Path('demo.sql').read_text()\n")
    assert run(args + ["--test-command", f"{sys.executable} check.py"]) == 3
    assert path.read_text() == sql
    assert ":killed 1 :survived 1" in (tmp_path / ".metrics/mutate/demo.edn").read_text()
    (tmp_path / "coverage").mkdir()
    (tmp_path / "coverage/lcov.info").write_text("SF:demo.sql\nDA:1,1\nend_of_record\n")
    assert covered_lines(tmp_path, path, "sql") == {1}
