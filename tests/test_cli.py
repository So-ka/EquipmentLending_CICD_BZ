"""CLI tests: the command surface now drives the public REST API."""
import pytest

from .conftest import drain_outbox

API_SUFFIX = "/api/v1"


def _cli(monkeypatch, stack, capsys, *argv):
    import lending

    monkeypatch.setenv("LENDING_ITEMS_API", stack.items + API_SUFFIX)
    monkeypatch.setenv("LENDING_LOANS_API", stack.loans + API_SUFFIX)
    try:
        lending.main(list(argv))
        code = 0
    except SystemExit as exc:
        code = exc.code
    drain_outbox()  # the CLI bypasses ProjectingClient; simulate the broker hop
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_full_session(stack, monkeypatch, capsys):
    run = lambda *a: _cli(monkeypatch, stack, capsys, *a)  # noqa: E731
    assert "No equipment registered" in run("equipment", "list")[1]
    assert "Added equipment 1" in run("equipment", "add", "--name", "Cam", "--description", "d")[1]
    assert "Updated equipment 1" in run("equipment", "update", "1", "--name", "Camera")[1]
    create = ("loan", "create", "--equipment", "1", "--from", "2026-11-01", "--to", "2026-11-05")
    assert "Created loan 1" in run(*create)[1]
    assert "Updated loan 1" in run("loan", "change", "1", "--to", "2026-11-06")[1]
    assert "2026-11-06" in run("loan", "list")[1]
    assert "No equipment available" in run("equipment", "search", "--from", "2026-11-02", "--to", "2026-11-03")[1]
    assert "Cancelled loan 1" in run("loan", "cancel", "1")[1]
    assert "Camera" in run("equipment", "search", "--from", "2026-11-02", "--to", "2026-11-03")[1]
    assert "Removed equipment 1" in run("equipment", "remove", "1")[1]
    assert "No loans found" in run("loan", "list")[1]


def test_cli_wrapper_shares_rules(stack, monkeypatch, capsys):
    run = lambda *a: _cli(monkeypatch, stack, capsys, *a)  # noqa: E731
    run("equipment", "add", "--name", "Cam")
    run("loan", "create", "--equipment", "1", "--from", "2026-11-01", "--to", "2026-11-05")
    code, _, err = run("loan", "create", "--equipment", "1", "--from", "2026-11-03", "--to", "2026-11-09")
    assert code == 1 and "already loaned" in err


def test_cli_errors_exit_1(stack, monkeypatch, capsys):
    code, _, err = _cli(monkeypatch, stack, capsys, "equipment", "remove", "9")
    assert code == 1 and "does not exist" in err


def test_cli_unreachable_api(monkeypatch, capsys):
    import lending

    monkeypatch.setenv("LENDING_ITEMS_API", "http://127.0.0.1:9/api/v1")
    with pytest.raises(SystemExit) as exit_info:
        lending.main(["equipment", "list"])
    assert exit_info.value.code == 1
    assert "unreachable" in capsys.readouterr().err
