"""Tests for Workspace scoping, adversarial path rejection, links, and atomic writes."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from agent_app.errors import InputError, PolicyError
from agent_app.workspace import MAX_FILE_BYTES, MAX_INPUT_FILE_BYTES, Workspace


def test_workspace_create_exclusive_and_untouched(tmp_path: Path) -> None:
    ws1 = Workspace.create(tmp_path)
    ws2 = Workspace.create(tmp_path)
    assert ws1.root != ws2.root
    assert ws1.root.name.startswith("run-")
    assert ws1.project.is_dir()
    assert ws1.meta.is_dir()

    # Non-directory parent rejected
    file_parent = tmp_path / "notadir"
    file_parent.write_text("x", encoding="utf-8")
    with pytest.raises(InputError) as exc:
        Workspace.create(file_parent)
    assert exc.value.code == "OUTPUT_UNWRITABLE"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        ".",
        "..",
        "../outside.txt",
        "a/../b.txt",
        "/etc/passwd",
        "//server/share/file.txt",
        "C:/temp/a.txt",
        "a\\b.txt",
        "a//b.txt",
        "a/",
        "foo:bar.txt",
        "foo\x00bar.txt",
        "foo.",
        "foo ",
        "CON",
        "con.txt",
        "LPT1.py",
        "COM¹.txt",
        "bad<char>.py",
        ".agent/secret.json",
        ".git/config",
        ".venv/bin/python",
        "node_modules/pkg/index.js",
        "__pycache__/mod.pyc",
        ".env",
        ".env.production",
        "server.pem",
        "private.key",
        "id_rsa",
        "credentials.json",
        "a" * 241,
    ],
)
def test_adversarial_paths_rejected(tmp_path: Path, bad_path: str) -> None:
    ws = Workspace.create(tmp_path)
    with pytest.raises(PolicyError) as exc:
        ws.resolve(bad_path, write=True)
    assert exc.value.code == "PATH_DENIED"


def test_allow_root_only_for_read_list(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    assert ws.resolve(".", write=False, allow_root=True) == ws.project
    with pytest.raises(PolicyError):
        ws.resolve(".", write=True, allow_root=True)


def test_case_fold_collision_rejected_on_all_platforms(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    ws.atomic_write("src/App.py", "print(1)\n", create_only=True)
    with pytest.raises(PolicyError) as exc:
        ws.resolve("src/app.py", write=True)
    assert exc.value.code == "PATH_DENIED"


def test_hardlink_rejected(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    linked = ws.project / "linked.txt"
    os.link(outside, linked)
    with pytest.raises(PolicyError) as exc:
        ws.resolve("linked.txt", write=False)
    assert exc.value.code == "PATH_DENIED"


def test_symlink_rejected_if_supported(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    link_path = ws.project / "sym"
    try:
        os.symlink(outside_dir, link_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation requires elevated privileges on this Windows host.")
    with pytest.raises(PolicyError) as exc:
        ws.resolve("sym/file.txt", write=True)
    assert exc.value.code == "PATH_DENIED"


def test_atomic_write_crlf_lf_stale_hash_secret_and_size_caps(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    sha1 = ws.atomic_write("README.md", "# Title\r\nBody\r\n", create_only=True)
    assert (ws.project / "README.md").read_bytes() == b"# Title\nBody\n"

    # Existing file requires matching expected_sha256 and surfaces current_sha256
    with pytest.raises(PolicyError) as exc1:
        ws.atomic_write("README.md", "# New\n", expected_sha256=None)
    assert exc1.value.code == "FILE_EXISTS"
    assert exc1.value.details.get("current_sha256") == sha1
    assert sha1 in exc1.value.message

    with pytest.raises(PolicyError) as exc2:
        ws.atomic_write("README.md", "# New\n", expected_sha256="0" * 64)
    assert exc2.value.code == "STALE_HASH"
    assert exc2.value.details.get("current_sha256") == sha1
    assert sha1 in exc2.value.message

    sha2 = ws.atomic_write("README.md", "# Updated\n", expected_sha256=sha1)
    assert sha2 != sha1

    # Secret pattern in content rejected without touching existing file
    with pytest.raises(PolicyError) as exc3:
        ws.atomic_write("app.py", "KEY = 'sk-1234567890abcdef1234567890'\n", create_only=True)
    assert exc3.value.code == "SECRET_DETECTED"
    assert not (ws.project / "app.py").exists()

    # Oversize file rejected
    with pytest.raises(PolicyError) as exc4:
        ws.atomic_write("big.txt", "x" * (MAX_FILE_BYTES + 1), create_only=True)
    assert exc4.value.code == "FILE_TOO_LARGE"

    # .env.example allowed
    ws.atomic_write(".env.example", "DEEPSEEK_API_KEY=your-key-here\n", create_only=True)
    snap = ws.snapshot()
    assert ".env.example" in snap["files"]
    assert "README.md" in snap["files"]


def test_read_input_validation(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)
    bom_md = tmp_path / "doc.md"
    bom_md.write_bytes(b"\xef\xbb\xbf# Hello\r\nWorld\r\n")
    assert ws.read_input(bom_md) == "# Hello\nWorld\n"

    bad_ext = tmp_path / "doc.txt"
    bad_ext.write_text("# Hi", encoding="utf-8")
    with pytest.raises(InputError):
        ws.read_input(bad_ext)

    empty_md = tmp_path / "empty.md"
    empty_md.write_bytes(b"")
    with pytest.raises(InputError):
        ws.read_input(empty_md)

    bad_utf8 = tmp_path / "bad.md"
    bad_utf8.write_bytes(b"\xff\xfe# hi")
    with pytest.raises(InputError):
        ws.read_input(bad_utf8)

    big_md = tmp_path / "big.md"
    big_md.write_bytes(b"a" * (MAX_INPUT_FILE_BYTES + 1))
    with pytest.raises(InputError) as exc:
        ws.read_input(big_md)
    assert exc.value.code == "INPUT_TOO_LARGE"
    _ = sys.platform


def test_workspace_meta_quotas_and_input_edge_cases(tmp_path: Path) -> None:
    ws = Workspace.create(tmp_path)

    with pytest.raises(PolicyError):
        ws.write_meta("../escape.json", {})

    with pytest.raises(PolicyError):
        ws.atomic_write("bin.txt", "abc\x00def", create_only=True)

    # Writing over an existing directory is forbidden
    (ws.project / "adir").mkdir()
    with pytest.raises(PolicyError):
        ws.atomic_write("adir", "hello\n", expected_sha256="0" * 64)

    # Expecting sha256 on non-existent file fails with STALE_HASH
    with pytest.raises(PolicyError) as exc_nf:
        ws.atomic_write("missing.py", "x = 1\n", expected_sha256="0" * 64)
    assert exc_nf.value.code == "STALE_HASH"

    # Excluded directories ignored in snapshot
    (ws.project / ".venv" / "lib").mkdir(parents=True)
    (ws.project / ".venv" / "lib" / "ignored.py").write_text("x=1\n", encoding="utf-8")
    assert ".venv/lib/ignored.py" not in ws.snapshot()["files"]

    # read_input NUL, whitespace, and missing file
    nul_md = tmp_path / "nul.md"
    nul_md.write_bytes(b"# Hi\x00")
    with pytest.raises(InputError):
        ws.read_input(nul_md)

    ws_md = tmp_path / "ws.md"
    ws_md.write_text("   \n\t\n", encoding="utf-8")
    with pytest.raises(InputError):
        ws.read_input(ws_md)

    with pytest.raises(InputError):
        ws.read_input(tmp_path / "nonexistent.md")


def test_qa_regressions_pytest_cache_excluded_permissions_and_rc_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace.create(tmp_path)
    chmod_modes: list[int] = []
    orig_chmod = os.chmod

    def spy_chmod(p, mode, *args, **kwargs):
        chmod_modes.append(mode)
        return orig_chmod(p, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", spy_chmod)
    ws.atomic_write("app.py", "x = 1\n", create_only=True)
    assert 0o644 in chmod_modes

    snap_before = ws.snapshot()["manifest_hash"]
    # Simulate pytest/mypy/coverage caches appearing inside project/
    (ws.project / ".pytest_cache" / "v" / "cache").mkdir(parents=True)
    (ws.project / ".pytest_cache" / "README.md").write_text("pytest cache", encoding="utf-8")
    (ws.project / ".mypy_cache").mkdir()
    (ws.project / ".mypy_cache" / "meta.json").write_text("{}", encoding="utf-8")
    (ws.project / ".coverage").write_text("cov", encoding="utf-8")
    (ws.project / "pkg.egg-info").mkdir()
    (ws.project / "pkg.egg-info" / "PKG-INFO").write_text("info", encoding="utf-8")

    snap_after = ws.snapshot()
    assert snap_after["manifest_hash"] == snap_before
    assert list(snap_after["files"].keys()) == ["app.py"]

    # Bug 8 & V2-3: .npmrc / pip.conf / .pypirc and host-managed lockfiles blocked from writes
    for bad_rc in (
        ".npmrc",
        ".yarnrc",
        ".yarnrc.yml",
        "pip.conf",
        "pip.ini",
        ".pypirc",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
    ):
        with pytest.raises(PolicyError) as exc:
            ws.resolve(bad_rc, write=True)
        assert exc.value.code == "PATH_DENIED"
