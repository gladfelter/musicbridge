import json

from musicbridge.cli import main


def run(argv, capsys):
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_status_json_in_demo(demo_env, capsys):
    code, out, _ = run(["--demo", "status", "--json"], capsys)
    assert code == 0
    payload = json.loads(out)
    assert payload["demo"] is True
    assert payload["providers"]["spotify"]["connected"] is True
    assert "library" in payload


def test_demo_seed_then_search(demo_env, capsys):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(["--demo", "search", "glass", "--json"], capsys)
    assert code == 0
    rows = json.loads(out)
    assert any("Glass Corridor" in row["title"] for row in rows)


def test_transfer_dry_run_json(demo_env, capsys):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(
        ["--demo", "transfer", "--from", "ytmusic", "--playlist", "Shoegaze", "--to", "spotify", "--dry-run", "--json"],
        capsys,
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["target_provider"] == "spotify"
    assert payload["counts"]["high"] >= 3
    assert len(payload["matches"]) == 4


def test_transfer_writes_playlist(demo_env, capsys):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(
        ["--demo", "transfer", "--from", "ytmusic", "--playlist", "Shoegaze", "--to", "spotify", "--name", "Copy"],
        capsys,
    )
    assert code == 0
    assert "created spotify playlist 'Copy'" in out
    code, out, _ = run(["--demo", "playlists", "--provider", "spotify", "--json"], capsys)
    names = [p["name"] for p in json.loads(out)["spotify"]]
    assert "Copy" in names


def test_discover_json_dry_run(demo_env, capsys):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(
        ["--demo", "discover", "--source", "ytmusic", "--playlist", "Shoegaze", "--count", "6", "--dry-run", "--json"],
        capsys,
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["ranked"]
    assert len(payload["seeds"]) == 4


def test_sql_rejects_writes(demo_env, capsys):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(["--demo", "sql", "DELETE FROM tracks"], capsys)
    assert code == 2
    assert "read-only" in out


def test_sql_select(demo_env, capsys):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(["--demo", "sql", "select count(*) as n from tracks", "--json"], capsys)
    assert code == 0
    assert json.loads(out)[0]["n"] > 0


def test_import_command(demo_env, capsys, fixtures):
    code, out, _ = run(["--demo", "import", "google-takeout", str(fixtures / "watch-history.json"), "--json"], capsys)
    assert code == 0
    assert json.loads(out)["inserted"] == 3


def test_stats_and_export(demo_env, capsys, tmp_path):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    code, out, _ = run(["--demo", "stats", "--json"], capsys)
    assert code == 0
    assert json.loads(out)["totals"]["plays"] > 0
    target = tmp_path / "dump.json"
    code, out, _ = run(["--demo", "export", str(target)], capsys)
    assert code == 0
    assert target.exists()
    assert "tracks" in json.loads(target.read_text())


def test_unknown_playlist_returns_error(demo_env, capsys):
    code, out, _ = run(["--demo", "show", "Nope"], capsys)
    assert code in (1, 2)
    assert "Nope" in out


def test_show_csv(demo_env, capsys, tmp_path):
    assert run(["--demo", "demo", "seed"], capsys)[0] == 0
    target = tmp_path / "playlist.csv"
    code, out, _ = run(["--demo", "show", "Shoegaze", "--csv", str(target)], capsys)
    assert code == 0
    assert target.read_text().startswith("position,title,artists")
