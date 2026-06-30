"""Default-FAIL contract invariants — the structural anti-silent-failure guard."""
import pytest

from agentnotes.contract import GATES, Contract


def test_fresh_contract_defaults_to_fail(tmp_path):
    c = Contract.create(tmp_path / "job")
    assert (tmp_path / "job" / "contract.json").exists()
    assert not c.all_pass()
    assert not any(c.passed(g) for g in GATES)
    assert c.first_failure_note() is not None


def test_unknown_gate_raises(tmp_path):
    c = Contract.create(tmp_path / "job")
    with pytest.raises(KeyError):
        c.pass_gate("does_not_exist", evidence="x")
    with pytest.raises(KeyError):
        c.fail_gate("does_not_exist", "x")


def test_pass_gate_requires_evidence(tmp_path):
    c = Contract.create(tmp_path / "job")
    with pytest.raises(ValueError):
        c.pass_gate(GATES[0], evidence="")


def test_fail_then_pass_and_persist(tmp_path):
    job = tmp_path / "job"
    c = Contract.create(job)

    c.fail_gate(GATES[0], "boom reason")
    assert not c.passed(GATES[0])
    assert c.first_failure_note() == "boom reason"

    c.pass_gate(GATES[0], evidence="ev0", note="note0")
    assert c.passed(GATES[0])
    assert not c.all_pass()  # second gate still open

    c.pass_gate(GATES[1], evidence="ev1")
    assert c.all_pass()
    assert c.first_failure_note() is None

    reloaded = Contract.load(job)
    assert reloaded.all_pass()
    assert reloaded.state[GATES[0]]["note"] == "note0"
