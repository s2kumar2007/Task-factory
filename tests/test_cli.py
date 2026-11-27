import main


def test_parser_knows_all_commands():
    parser = main.build_parser()
    for cmd in (["analyze"], ["generate", "--track", "A", "--n", "3"], ["validate", "--task", "tasks/x"],
                ["eval", "--models", "a,b"], ["report"], ["run-all", "--seed", "42"]):
        assert parser.parse_args(cmd).command == cmd[0]


def test_analyze_command_succeeds(capsys):
    assert main.main(["analyze"]) == 0
    assert "36 passed" in capsys.readouterr().out
