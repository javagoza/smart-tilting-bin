"""The README must keep describing what the program really has.

* every configuration key has a row in the "Configuration reference", with the real default, and no row
  describes a key that does not exist;
* every command and option of the command line is in the README, and nothing else is;
* both shipped TOML files mention every key and load.
"""
import dataclasses
import inspect
import os
import re

import pytest

from tiltie import app
from tiltie.config import Config, load

try:
    import tomllib
except ModuleNotFoundError:          # Python 3.9 / 3.10
    import tomli as tomllib          # type: ignore

ROOT = os.path.join(os.path.dirname(__file__), "..")
README = open(os.path.join(ROOT, "README.md"), encoding="utf8").read()


def section(title):
    """Text of a '## ' section of the README."""
    m = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(title), README, re.S | re.M)
    assert m, "README has no section '## %s'" % title
    return m.group(1)


def cells(row):
    """Cells of a Markdown table row ('\\|' is a literal pipe)."""
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row.strip())[1:-1]]


def config_keys():
    cfg = Config()
    return {"%s.%s" % (s.name, f.name): (getattr(cfg, s.name), f)
            for s in dataclasses.fields(cfg) for f in dataclasses.fields(getattr(cfg, s.name))}


def documented_rows():
    rows = {}
    for line in section("Configuration reference").splitlines():
        m = re.match(r"\| `([a-z_]+\.[a-z_]+)` \|", line)
        if m:
            assert m.group(1) not in rows, "%s is documented twice" % m.group(1)
            rows[m.group(1)] = cells(line)
    return rows


def parse_default(cell):
    text = cell.strip("`")
    if text == "none":
        return None
    return tomllib.loads("v = " + text)["v"]


def test_every_configuration_key_is_documented_and_nothing_else():
    rows, keys = documented_rows(), config_keys()
    assert sorted(set(keys) - set(rows)) == [], "keys without a row in the README"
    assert sorted(set(rows) - set(keys)) == [], "rows in the README for keys that do not exist"


@pytest.mark.parametrize("key", sorted(config_keys()))
def test_documented_default_is_the_real_default(key):
    section_obj, field = config_keys()[key]
    row = documented_rows()[key]
    assert len(row) == 4, "row of %s must have key, type, default and meaning" % key
    assert row[3], "%s has no description" % key
    assert parse_default(row[2]) == getattr(section_obj, field.name), "%s: the README default is wrong" % key


def test_every_configuration_section_has_a_heading():
    text = section("Configuration reference")
    for name in (f.name for f in dataclasses.fields(Config())):
        assert re.search(r"^### `\[%s\]`" % name, text, re.M), "no '### `[%s]`' heading" % name


@pytest.mark.parametrize("path", ["config/tiltie.toml", "tiltie.toml"])
def test_shipped_toml_mentions_every_key_and_loads(path):
    text = open(os.path.join(ROOT, path), encoding="utf8").read()
    parts = re.split(r"^\[([a-z_.]+)\]\s*$", text, flags=re.M)
    sections = {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}
    missing = []
    for key in config_keys():
        sec, name = key.split(".")
        if key == "actuation.steps":                       # a table: shown as "# [actuation.steps]"
            if "[actuation.steps]" not in text:
                missing.append(key)
        elif not re.search(r"^\s*#?\s*%s\s*=" % name, sections.get(sec, ""), re.M):
            missing.append(key)
    assert missing == []
    load(os.path.join(ROOT, path))


# ------------------------------------------------------------------------------------ command line
def test_every_command_and_option_is_in_the_readme():
    parser = app.build_parser()
    text = section("Command line")
    for command in app.COMMANDS:
        assert re.search(r"^\| `%s` \|" % re.escape(command), text, re.M), "command %s is not in the table" % command
    options = {o for a in parser._actions for o in a.option_strings}
    for option in options:
        assert re.search(r"`%s`|`%s " % (re.escape(option), re.escape(option)), text), "option %s is not documented" % option


def test_the_readme_lists_no_command_that_does_not_exist():
    text = section("Command line")
    table = text[text.index("| Command |"):]
    table = table[:table.index("\n\n")]                       # the commands table ends at the blank line
    listed = {re.match(r"`([a-z-]+)`", cells(line)[0]).group(1) for line in table.splitlines()[2:]}
    assert listed == set(app.COMMANDS)


def test_help_describes_every_command():
    parser = app.build_parser()
    out = parser.format_help()
    for command, text in app.COMMANDS.items():
        assert command in out and text in out


def test_simulate_keys_in_the_readme_are_exactly_the_ones_the_simulator_handles():
    source = inspect.getsource(app._keyboard)
    handled = set(re.findall(r'k == "([a-z])"', source)) | set(re.findall(r'"([a-z])": "[A-Z]+"', source))
    text = section("Command line")
    table = text[text.index("**Keys of `simulate`**"):text.index("**Other scripts**")]
    documented = set()
    for line in table.splitlines():
        if line.startswith("| `"):
            documented |= set(re.findall(r"`([a-z])(?: \d+)?`", cells(line)[0]))
    assert handled == {"q", "i", "p", "a", "h", "d", "u", "n", "l", "r", "c"}, "the simulator keys changed"
    assert documented == handled


def test_every_extra_of_pyproject_is_documented():
    text = open(os.path.join(ROOT, "pyproject.toml"), encoding="utf8").read()
    extras = tomllib.loads(text)["project"]["optional-dependencies"]
    table = section("Command line")
    for extra in extras:
        assert re.search(r"^\| `%s` \|" % extra, table, re.M), "extra [%s] is not in the README" % extra


def test_internal_links_of_the_readme_point_to_headings():
    text = re.sub(r"```.*?```", "", README, flags=re.S)       # headings inside code blocks do not count

    def slug(heading):
        heading = re.sub(r"[`*]", "", heading.strip().lower())
        return re.sub(r"[^\w\- ]", "", heading).replace(" ", "-")

    slugs = {slug(m.group(2)) for m in re.finditer(r"^(#{1,6})\s+(.*)$", text, re.M)}
    links = re.findall(r"\]\(#([^)]+)\)", text)
    assert len(links) >= 10
    assert [l for l in links if l not in slugs] == []
