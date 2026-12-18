from mutator.coverage import covered_lines
from mutator.crapper_link import ensure_crapper
from mutator.functions import sites_in_file
from mutator.runner import test_plan as plan
from mutator.sites import apply_site
from mutator.sources import iter_source_files
from mutator.workers import create_workers


def test_method_body_and_utf8_offsets(tmp_path):
    source = r'''<?php namespace Drupal\demo;
class Check {
  private function ok($x = 0) {
    $s = "тест ! 0"; // true
    return !$x?->ok() || ($x === TRUE and $x !== false) ?? 1;
  }
}'''
    sites = sites_in_file(source, tmp_path / "Check.php", tmp_path, "Check.php")
    assert {(s.namespace, s.form_id, s.line) for s in sites} == {
        (r"Drupal\demo\Check", "defn-/ok", 5)}
    assert [(s.original, s.mutant) for s in sites] == [
        ("!", ""), ("?->", "->"), ("||", "&&"), ("===", "!=="), ("TRUE", "false"),
        ("and", "or"), ("!==", "==="), ("false", "true"), ("??", "?:"), ("1", "0")]
    site = sites[1]
    assert apply_site(source, site.start, site.end, site.mutant) == source.replace("?->", "->")


def test_drupal_hooks(tmp_path):
    folder = tmp_path / "web/modules/custom/demo"
    folder.mkdir(parents=True)
    files = [folder / ("demo." + ext) for ext in "php module install inc theme profile engine".split()]
    for path in files + [folder / "DemoTest.php", folder / "tests/fixture.module"]:
        path.parent.mkdir(exist_ok=True)
        path.write_text("<?php function demo_help() { return true; }")
    assert set(iter_source_files([tmp_path], tmp_path, ensure_crapper())) == set(files)
    path = folder / "demo.module"
    site, = sites_in_file(path.read_text(), path, tmp_path, str(path.relative_to(tmp_path)))
    assert (site.namespace, site.form_id) == ("web.modules.custom.demo.demo", "defn/demo_help")


def test_phpunit_and_worker_autoload(tmp_path):
    source = tmp_path / "app/src/Check.php"
    copies = ["app/phpunit.xml.dist", "vendor/bin/phpunit", "vendor/autoload.php",
              "vendor/composer/autoload_real.php", "app/tests/CheckTest.php"]
    for path in [source, *(tmp_path / name for name in copies)]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original")
    assert plan(tmp_path, source, "php", None) == (
        ["php", "../vendor/bin/phpunit", "--do-not-cache-result"], tmp_path / "app")
    worker, = create_workers(tmp_path / "target/run", tmp_path, "app/src/Check.php", b"mutant", 1)
    for name in copies:
        assert (worker / name).resolve().is_relative_to(worker)
        assert (worker / name).read_text() == "original"
    assert (worker / "app/src/Check.php").read_text() == "mutant"
    assert source.read_text() == "original"


def test_php_clover_before_lcov(tmp_path):
    folder = tmp_path / "coverage"
    folder.mkdir()
    path = tmp_path / "src/check.php"
    (folder / "lcov.info").write_text("SF:src/check.php\nDA:9,1\nend_of_record\n")
    assert covered_lines(tmp_path, path, "php") == {9}
    (folder / "clover.xml").write_text(
        '<coverage><project><file name="/app/src/check.php">'
        '<line num="2" type="stmt" count="1"/><line num="3" type="stmt" count="0"/>'
        '</file></project></coverage>')
    assert covered_lines(tmp_path, path, "php") == {2}
