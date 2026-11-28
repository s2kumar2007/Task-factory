import main


def test_parser_knows_all_commands():
    parser = main.build_parser()
    for cmd in (["analyze"], ["generate", "--track", "A", "--n", "3"], ["validate", "--task", "tasks/x"],
                ["eval", "--models", "a,b"], ["report"], ["run-all", "--seed", "42"]):
        assert parser.parse_args(cmd).command == cmd[0]


def test_analyze_command_succeeds(capsys):
    assert main.main(["analyze"]) == 0
    assert "36 passed" in capsys.readouterr().out


def test_demo_command_runs_fast_and_proves_gates(capsys):
    import time

    t0 = time.monotonic()
    rc = main.main(["demo"])
    elapsed = time.monotonic() - t0
    out = capsys.readouterr().out
    assert rc == 0
    assert elapsed < 60
    assert "1. Base repo (before patch):  FAIL" in out
    assert "2. Patched repo (Gate 2):     PASS" in out
    assert "3. Existing suite (Gate 3):   PASS" in out
    assert "4. Patch removed (reverse):   FAIL" in out
    assert "report.html" in out
