import copy
import csv

import pytest
import yaml

from agent_platform import servicenow


@pytest.fixture
def config():
    return yaml.safe_load(servicenow.CONFIG.read_text())


def test_nothing_the_repository_has_is_left_out(config):
    assert servicenow.missing(config) == []


def test_nothing_unfit_to_send_is_in_it(config):
    assert servicenow.unfit(config) == []


@pytest.mark.parametrize(
    "words",
    [
        "Holds £500",
        "Buys shares each week",
        "Calls demo.trading212.com",
        "Costs 5 a month",
    ],
)
def test_unfit_words_are_refused(config, words, tmp_path):
    config["agents"]["ops"]["description"] = words
    with pytest.raises(ValueError):
        servicenow.write(config, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_something_new_without_an_entry_stops_the_build(config, tmp_path):
    del config["agents"]["ops"]
    with pytest.raises(ValueError, match="ops has no entry"):
        servicenow.write(config, tmp_path)


def test_only_the_approved_columns_leave(config, tmp_path):
    for path in servicenow.write(copy.deepcopy(config), tmp_path):
        header = tuple(next(csv.reader(path.open())))
        assert header == (
            servicenow.LINK if path.stem in servicenow.LINK_FILES else servicenow.RECORD
        )


def test_every_link_names_a_record(config):
    out = servicenow.build(config)
    names = {
        r["name"]
        for k, rows in out.items()
        if k not in servicenow.LINK_FILES
        for r in rows
    }
    for link in out["relationships"] + out["asset_links"]:
        assert {link["parent"], link["child"]} <= names


def test_every_name_carries_the_mark(config):
    out = servicenow.build(config)
    for name, rows in out.items():
        if name not in servicenow.LINK_FILES:
            assert all(row["name"].startswith(f"{config['mark']} ") for row in rows)
