"""File selection must be consistent across scans, previews and docs."""

from pathlib import Path

import click
import pytest

from clausi.core import scanner
from clausi.core.docs_generator import DocsGenerator


def test_unreadable_ignore_rules_stop_scan_and_docs(tmp_path):
    (tmp_path / "private.py").write_text("private data")
    (tmp_path / ".clausiignore").write_bytes(b"private.py\n\xff")
    with pytest.raises(click.UsageError, match=r"\.clausiignore"):
        scanner.scan_directory(str(tmp_path))
    with pytest.raises(click.UsageError, match=r"\.clausiignore"):
        DocsGenerator(tmp_path, tmp_path / "out").scan_project()


def test_invalid_ignore_flags_stop_before_reading_files(tmp_path, monkeypatch):
    def fail(patterns):
        raise ValueError("invalid pattern")

    monkeypatch.setattr(scanner, "gitignore_spec", fail)
    with pytest.raises(click.UsageError, match="--ignore"):
        scanner.build_ignore_matcher(str(tmp_path), ["private.py", "!"])


def test_subfolder_matches_parent_and_legacy_ignore_paths(tmp_path):
    root = tmp_path / "pkg" / "src"
    root.mkdir(parents=True)
    (tmp_path / ".clausiignore").write_text(
        "/pkg/src/private.py\npkg/src/hidden/\n/legacy.py\n"
        "/pkg/src/local-*.py\n!/pkg/src/local-example.py\n"
    )
    names = [
        "private.py", "hidden/data.py", "legacy.py", "local-only.py",
        "local-example.py", "cli.py", "app.py",
    ]
    for name in names:
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text("pass")
    # This caller is outside the project. The CLI accepts the scan root or
    # its basename as a prefix, not an arbitrary ancestor like pkg.
    flags = ["/cli.py", "/pkg/src/app.py"]
    matcher = scanner.build_ignore_matcher(str(root), flags)
    files, coverage = scanner.scan_directory_with_coverage(str(root), ignore_matcher=matcher)
    assert {f["path"] for f in files} == {"app.py", "local-example.py"}
    assert {Path(f["path"]).as_posix(): f["rule"] for f in coverage["ignored"]} == {
        "private.py": ".clausiignore",
        "hidden/data.py": ".clausiignore",
        "legacy.py": ".clausiignore",
        "local-only.py": ".clausiignore",
        "cli.py": "--ignore pattern",
    }
    kept, ignored = scanner.filter_ignored_files_with_manifest(
        [{"path": str(Path(name))} for name in names], str(root), flags
    )
    assert {f["path"] for f in kept} == {f["path"] for f in files}
    assert sorted(ignored, key=lambda f: f["path"]) == sorted(
        coverage["ignored"], key=lambda f: f["path"]
    )


@pytest.mark.parametrize("pattern", [
    "src/secret.py", "/src/secret.py", "src/", r"src\secret.py", r"\src\secret.py", "src\\",
])
def test_inherited_ignore_matches_subfolder_before_open(tmp_path, monkeypatch, pattern):
    src = tmp_path / "src"
    src.mkdir()
    secret = src / "secret.py"
    secret.write_text("private data")
    (tmp_path / ".clausiignore").write_text(pattern + "\n", encoding="utf-8-sig")
    reads = []
    original_open = open

    def record_open(path, *args, **kwargs):
        reads.append(Path(path))
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(scanner, "open", record_open, raising=False)
    files, coverage = scanner.scan_directory_with_coverage(str(src))
    assert secret not in reads
    assert files == []
    assert coverage["ignored"] == [{"path": "secret.py", "rule": ".clausiignore"}]


@pytest.mark.parametrize("root,pattern", [
    ("src", "secret.py"), ("src", "src/secret.py"), ("src", "/src/secret.py"),
    ("src", r"src\secret.py"), ("src", "src/"), ("pkg/src", "./pkg/src/secret.py"),
])
def test_cli_ignore_matches_scan_and_working_directory_paths(tmp_path, monkeypatch, root, pattern):
    monkeypatch.chdir(tmp_path)
    src = tmp_path / root
    src.mkdir(parents=True)
    (src / "secret.py").write_text("private data")
    files, coverage = scanner.scan_directory_with_coverage(
        root, ignore_matcher=scanner.build_ignore_matcher(root, [pattern]))
    assert files == []
    assert coverage["ignored"] == [{"path": "secret.py", "rule": "--ignore pattern"}]


def test_explicit_exceptions_keep_their_own_scope(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / ".clausiignore").write_text("*.py\n!/src/keep.py\n")
    for name in ("keep.py", "private.py", "keep.ts", "private.ts"):
        (src / name).write_text("pass")
    matcher = scanner.build_ignore_matcher(str(src), ["*.ts", "!/keep.ts"])
    files, _ = scanner.scan_directory_with_coverage(str(src), ignore_matcher=matcher)
    assert {f["path"] for f in files} == {"keep.py", "keep.ts"}


@pytest.mark.parametrize("scan", [".", "src", "src/pkg"])
def test_nested_ignore_files_are_additive_and_local(tmp_path, scan):
    src = tmp_path / "src"
    pkg = src / "pkg"
    pkg.mkdir(parents=True)
    (tmp_path / ".clausiignore").write_text("/src/pkg/root.py\n")
    (src / ".clausiignore").write_text("/pkg/middle.py\n!pkg/root.py\n")
    (pkg / ".clausiignore").write_text("/local*.py\n!/local_example.py\n")
    for name in ["root.py", "middle.py", "local.py", "local_example.py", "app.py"]:
        (pkg / name).write_text("pass")
    (tmp_path / "local.py").write_text("outside nested rules")
    root = tmp_path / scan
    files, coverage = scanner.scan_directory_with_coverage(str(root))
    kept = {root / f["path"] for f in files}
    expected = {pkg / "app.py", pkg / "local_example.py"}
    if scan == ".":
        expected.add(tmp_path / "local.py")
    assert kept == expected
    assert coverage["clausiignore_files"] == [
        str(directory / ".clausiignore") for directory in [tmp_path, src, pkg]
    ]
    docs = DocsGenerator(root, tmp_path / "out")
    docs.scan_project()
    assert {root / f["path"] for f in docs.files} == expected


def test_warns_only_about_unmatched_patterns(tmp_path, monkeypatch):
    (tmp_path / ".clausiignore").write_text("# comment\n*.py\n/secret.py\nnever.py\n")
    (tmp_path / "secret.py").write_text("private")
    src = tmp_path / "src"
    src.mkdir()
    (src / ".clausiignore").write_text("nested.py\n")
    messages = []
    monkeypatch.setattr(scanner.console, "print", lambda message, **kwargs: messages.append(message))
    matcher = scanner.build_ignore_matcher(str(tmp_path), ["typo/*.py", "secret.py"])
    scanner.scan_directory_with_coverage(str(tmp_path), ignore_matcher=matcher)
    warnings = [m for m in messages if "matched no files" in m]
    assert len(warnings) == 3
    assert any("--ignore" in m and "typo/*.py" in m for m in warnings)
    assert any(".clausiignore" in m and "never.py" in m for m in warnings)
    assert any(str(src / ".clausiignore") in m and "nested.py" in m for m in warnings)


def test_invalid_nested_ignore_stops_scan_and_docs(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / ".clausiignore").write_bytes(b"private.py\n\xff")
    (src / "private.py").write_text("private data")
    with pytest.raises(click.UsageError, match=r"\.clausiignore"):
        scanner.scan_directory(str(tmp_path))
    with pytest.raises(click.UsageError, match=r"\.clausiignore"):
        DocsGenerator(tmp_path, tmp_path / "out").scan_project()


def test_docs_context_excludes_ignored_paths_and_metadata(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / ".clausi").mkdir()
    (root / ".clausi" / "remediation.yml").write_text("ticket: private")
    (root / "README.md").write_text("private readme")
    (root / "package.json").write_text('{"name": "private project"}')
    (root / "private").mkdir()
    (root / "private" / "data.py").write_text("private data")
    (root / "app.py").write_text("pass")
    docs = DocsGenerator(root, tmp_path / "out")
    docs.scan_project()
    assert docs.readme_content == "private readme"
    assert docs.package_info["name"] == "private project"
    assert "remediation.yml" not in docs._build_context()

    # The same instance must discard old context if the user changes the exclusions.
    (tmp_path / ".clausiignore").write_text(
        "src/README.md\nsrc/package.json\nsrc/private/\n"
    )
    docs.scan_project()
    context = docs._build_context()
    assert "app.py" in context
    assert "private" not in context
    assert "package.json" not in context
    assert "README.md" not in context


def test_links_cannot_reintroduce_files_into_scan_or_docs(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / ".clausiignore").write_text("private.py\n")
    (root / "private.py").write_text("ignored data")
    (root / "app.py").write_text("pass")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("outside data")
    try:
        (root / "ignored-link.py").symlink_to(root / "private.py")
        (root / "outside-link.py").symlink_to(outside / "secret.py")
        (root / "README.md").symlink_to(outside / "secret.py")
        (root / "dangling.py").symlink_to(outside / "missing.py")
        (root / "linked-dir").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Cannot create symbolic links: {exc}")
    files, coverage = scanner.scan_directory_with_coverage(str(root))
    assert [f["path"] for f in files] == ["app.py"]
    assert set(coverage["skipped_symlinks"]) == {
        "ignored-link.py", "outside-link.py", "README.md", "dangling.py", "linked-dir",
    }
    assert not coverage["unreadable"]
    docs = DocsGenerator(root, tmp_path / "out")
    docs.scan_project()
    assert [f["path"] for f in docs.files] == ["app.py"]
    context = docs._build_context()
    assert "outside data" not in context
    assert "linked-dir" not in context
    assert "ignored data" not in context


def test_link_in_explicit_scan_root_is_rejected_before_loading_rules(tmp_path):
    target = tmp_path / "outside"
    (target / "src").mkdir(parents=True)
    (target / ".clausiignore").write_bytes(b"\xff")
    link = tmp_path / "alias"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Cannot create symbolic links: {exc}")
    for root in (link, link / "src", link / ".." / "outside"):
        with pytest.raises(click.UsageError, match="link or junction"):
            scanner.scan_directory(str(root))
        with pytest.raises(click.UsageError, match="link or junction"):
            DocsGenerator(root, tmp_path / "out").scan_project()


def test_linked_ignore_file_is_never_opened(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    outside = tmp_path / "rules"
    outside.write_bytes(b"\xff")
    try:
        (src / ".clausiignore").symlink_to(outside)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Cannot create symbolic links: {exc}")
    with pytest.raises(click.UsageError, match="regular file"):
        scanner.scan_directory(str(src))
