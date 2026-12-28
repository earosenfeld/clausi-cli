"""File scanning and filtering logic."""

import contextlib
import os
import stat
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import click

from clausi.utils.console import console

try:
    import pathspec
except ImportError:
    pathspec = None


def gitignore_spec(lines):
    """A matcher for .gitignore-style patterns.

    pathspec deprecated the "gitwildmatch" factory (warned on every use as of
    pathspec 0.12/1.x, 2026-12) in favour of GitIgnoreSpec, which also follows
    git's rules for negated patterns. Older pathspec without it still works.
    """
    if pathspec is None:
        raise click.UsageError("Install pathspec to apply the file exclusions.")
    spec_cls = getattr(pathspec, "GitIgnoreSpec", None)
    if spec_cls is not None:
        return spec_cls.from_lines(lines)
    return pathspec.PathSpec.from_lines("gitwildmatch", lines)


# File extensions Clausi can currently analyze. Anything else is reported as
# skipped rather than silently dropped - a reader must be able to tell the
# difference between "inspected and clean" and "never looked at".
SUPPORTED_EXTENSIONS = {
    '.py', '.js', '.ts', '.java', '.cpp', '.h', '.hpp', '.c', '.cs', '.go',
    '.rs', '.swift',
    # Added 2026-12-04: React/Next.js components (.tsx/.jsx) were skipped, so a
    # typical web app's UI - where consent, notices and AI disclosures live -
    # was never examined. Likewise the other common app languages.
    '.tsx', '.jsx', '.mjs', '.cjs', '.vue', '.svelte',
    '.kt', '.kts', '.scala', '.rb', '.php', '.dart', '.m', '.mm',
    # Infrastructure and schema code: where encryption, retention and access
    # controls are actually set (SOC 2, HIPAA, GDPR Art. 32).
    '.tf', '.sql',
}

# Directories that hold dependencies, build output, or tool caches rather than
# the project's own source. Scanning them bills the user to audit third-party
# code and attributes other people's findings to their project.
#
# Every exclusion here is reported in the scan manifest, so a user who keeps
# real source in one of these can see that it was skipped.
EXCLUDE_DIRS = {
    # Version control and editors
    ".git", ".hg", ".svn", ".idea", ".vscode",
    # Python environments, caches, and packaging
    "venv", ".venv", "site-packages", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", ".nox", ".eggs", "htmlcov",
    # JavaScript dependencies and framework build output
    "node_modules", "bower_components", ".next", ".nuxt", ".svelte-kit",
    # Vendored dependencies (Go, PHP/Composer)
    "vendor",
    # Build output
    "dist", "build", "target", ".gradle", ".terraform",
}
# Clausi's own control files are not project code; listing them as "unsupported"
# is noise in the coverage manifest.
EXCLUDE_FILES = {".DS_Store", "*.egg-info", "*.pyc", "*.pyo", ".clausiignore"}

# Cap on how many example paths to keep per skip reason, so the manifest stays
# readable on a large repository while still being concrete.
MAX_MANIFEST_EXAMPLES = 10


def _is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise click.UsageError(f"Cannot check {path}: {exc}") from exc
    # Path.is_junction() is only available from Python 3.12.
    return stat.S_ISLNK(info.st_mode) or (
        os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    )


def validate_scan_root(path: str | Path) -> None:
    """Check explicit roots before resolving paths or creating output."""
    root = Path(path).absolute()
    for part in (*reversed(root.parents), root):
        if _is_link(part):
            raise click.UsageError(
                f"Scan path contains a link or junction at {part}. "
                "Choose the directory directly."
            )


def walk_without_symlinks(
    root: Path, skipped: List[str],
) -> Iterator[Tuple[Path, List[str], List[str]]]:
    """Walk like os.walk, recording link names without opening their targets.

    os.walk already avoids descending into directory symlinks, but it still
    lists file symlinks alongside ordinary files. An alias can point outside
    the project or to a file excluded under its original name.
    """
    validate_scan_root(root)
    for directory, dirs, files in os.walk(root):
        current = Path(directory)

        def keep(name: str) -> bool:
            path = current / name
            if _is_link(path):
                skipped.append(str(path.relative_to(root)))
                return False
            return True

        dirs[:] = [name for name in dirs if keep(name)]
        yield current, dirs, [name for name in files if keep(name)]


def scan_directory_with_coverage(
    path: str, exclude_paths: Optional[Iterable[Path]] = None,
    ignore_matcher=None,
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    """Discover analyzable files and record everything that was not analyzed.

    Returns (files, coverage). Coverage exists so a scan can state its own
    limits: silently ignoring a file class makes a clean report indistinguishable
    from an unexamined one.
    """
    files_to_analyze: List[Dict[str, str]] = []
    unsupported: Dict[str, int] = {}
    unsupported_examples: Dict[str, List[str]] = {}
    excluded_dirs: Dict[str, int] = {}
    skipped_symlinks: List[str] = []
    unreadable: List[Dict[str, str]] = []
    ignored: List[Dict[str, str]] = []
    root_path = Path(os.path.abspath(path))
    if ignore_matcher is None:
        ignore_matcher = build_ignore_matcher(path)

    # Clausi's own output and state directories. A repeat scan would otherwise
    # discover the reports from the previous run and list our own PDF and CSV
    # as "unsupported files" in the coverage manifest of every scan after the
    # first. Passed in rather than hardcoded because the output directory is
    # configurable and can sit anywhere.
    skip_roots = set()
    for candidate in (exclude_paths or []):
        with contextlib.suppress(OSError):
            skip_roots.add(Path(candidate).resolve())

    def _is_skipped(directory: Path) -> bool:
        if not skip_roots:
            return False
        try:
            resolved = directory.resolve()
        except OSError:
            return False
        return any(
            resolved == skip or skip in resolved.parents for skip in skip_roots
        )

    for root, dirs, files in walk_without_symlinks(root_path, skipped_symlinks):
        if isinstance(ignore_matcher, _IgnoreMatcher):
            ignore_matcher.load_directory(root)
        pruned = [d for d in dirs if d in EXCLUDE_DIRS]
        for d in pruned:
            excluded_dirs[d] = excluded_dirs.get(d, 0) + 1
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]

        own_output = [d for d in dirs if _is_skipped(root / d)]
        for d in own_output:
            excluded_dirs[f"{d} (Clausi output)"] = (
                excluded_dirs.get(f"{d} (Clausi output)", 0) + 1
            )
        dirs[:] = [d for d in dirs if d not in own_output]

        for file in files:
            file_path = root / file
            if file in EXCLUDE_FILES or any(file_path.match(pattern) for pattern in EXCLUDE_FILES):
                continue

            try:
                rel_path = str(file_path.relative_to(root_path))
            except ValueError:
                rel_path = str(file_path)

            if file_path.suffix not in SUPPORTED_EXTENSIONS:
                ext = file_path.suffix or "(no extension)"
                unsupported[ext] = unsupported.get(ext, 0) + 1
                examples = unsupported_examples.setdefault(ext, [])
                if len(examples) < MAX_MANIFEST_EXAMPLES:
                    examples.append(rel_path)
                continue

            # Checked before the read, not after.
            rule = ignore_matcher(rel_path) if ignore_matcher else None
            if rule:
                ignored.append({"path": rel_path, "rule": rule})
                continue

            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                files_to_analyze.append({
                    "path": rel_path,
                    "content": content,
                    "type": file_path.suffix[1:],
                    "size": os.path.getsize(file_path)
                })
            except Exception as e:
                unreadable.append({"path": rel_path, "reason": str(e)})
                console.print(f"[yellow]Warning: Could not read {file_path}: {e}[/yellow]")

    if isinstance(ignore_matcher, _IgnoreMatcher):
        ignore_matcher.warn_unmatched()
    coverage = {
        "clausiignore_files": getattr(ignore_matcher, "sources", []),
        "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        "discovered": len(files_to_analyze),
        "skipped_unsupported_extension": dict(sorted(unsupported.items(), key=lambda kv: -kv[1])),
        "skipped_unsupported_examples": unsupported_examples,
        "skipped_excluded_directories": dict(sorted(excluded_dirs.items(), key=lambda kv: -kv[1])),
        "skipped_symlinks": skipped_symlinks,
        "unreadable": unreadable,
        "ignored": ignored,
    }
    return files_to_analyze, coverage


def scan_directory(path: str) -> List[Dict[str, str]]:
    """Scan directory for files to analyze, excluding common junk folders/files."""
    files, _ = scan_directory_with_coverage(path)
    return files


def _ignore_file(directory: Path) -> Optional[Path]:
    ignore_file = directory / ".clausiignore"
    try:
        mode = ignore_file.lstat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise click.UsageError(f"Cannot check {ignore_file}: {exc}") from exc
    if not stat.S_ISREG(mode):
        raise click.UsageError(f"Use a regular file for {ignore_file}.")
    return ignore_file


def find_clausiignore_file(project_path: str) -> Optional[Path]:
    """Return the nearest ignore file for callers that only need its location."""
    validate_scan_root(project_path)
    root = Path(os.path.abspath(project_path))
    for directory in (root, *root.parents):
        path = _ignore_file(directory)
        if path:
            return path
    return None


def _normalize_pattern(pattern: str) -> str:
    """Allow Windows separators while retaining escaped leading # and !."""
    pattern = pattern.strip().replace("\\ ", " ")
    if pattern.startswith(("\\#", "\\!")):
        return pattern[:2] + pattern[2:].replace("\\", "/")
    return pattern.replace("\\", "/").removeprefix("./")


def parse_clausiignore_file(clausiignore_path: Path) -> Optional[Any]:
    """Parse .clausiignore file and return a PathSpec object."""
    try:
        with open(clausiignore_path, 'r', encoding='utf-8-sig') as f:
            patterns = f.readlines()

        # Remove empty lines and comments
        patterns = [_normalize_pattern(line) for line in patterns
                    if line.strip() and not line.lstrip().startswith('#')]

        if not patterns:
            return None

        return gitignore_spec(patterns)
    except Exception as exc:
        # Falling back to no exclusions could send private files to the AI.
        raise click.UsageError(f"Cannot apply {clausiignore_path}: {exc}") from exc


class _IgnoreMatcher:
    """Cache applicable rules per directory for scans, previews and docs.

    Each ignore file can make exceptions to its own patterns, but a nested
    file cannot undo an exclusion made by its parent or by the command line.
    """

    def __init__(self, root: Path, patterns: List[str]):
        self.root = root
        self.sources: List[str] = []
        self._directories: Dict[Path, List[Tuple[Path, Any]]] = {}
        self._unmatched: Dict[str, List[Any]] = {}
        self._cli = None
        if patterns:
            try:
                self._cli = gitignore_spec([_normalize_pattern(p) for p in patterns])
            except Exception as exc:
                raise click.UsageError(f"Cannot apply --ignore patterns: {exc}") from exc
            self._track("--ignore", self._cli)
            # Accept both "secret.py" and "src/secret.py" for a scan of src.
            self._prefixes = ["", root.name + "/"]
            cwd = Path.cwd()
            if root != cwd and root.parent != cwd and root.is_relative_to(cwd):
                self._prefixes.append(root.relative_to(cwd).as_posix() + "/")

        self.load_directory(root)

    def _track(self, source: str, spec) -> None:
        self._unmatched[source] = [p for p in spec.patterns if p.include is not None]

    def load_directory(self, directory: Path) -> List[Tuple[Path, Any]]:
        if directory in self._directories:
            return self._directories[directory]
        parent_rules = self.load_directory(directory.parent) if directory.parent != directory else []
        path = _ignore_file(directory)
        if path:
            spec = parse_clausiignore_file(path)
            if spec:
                self.sources.append(str(path))
                self._track(str(path), spec)
                parent_rules = [*parent_rules, (path, spec)]
                console.print(f"Using .clausiignore: {path}", markup=False, highlight=False)
        self._directories[directory] = parent_rules
        return parent_rules

    def _matches(self, source: str, spec, paths: List[str]) -> bool:
        # Let pathspec handle negation and rule priority. Track all matching
        # patterns separately so overlapping exclusions don't trigger warnings.
        remaining = self._unmatched[source]
        if remaining:
            self._unmatched[source] = [
                p for p in remaining if not any(p.match_file(path) for path in paths)
            ]
        # An explicit exception relative to the rule's own directory takes
        # priority over the same path written with a compatibility prefix.
        for path in paths:
            if spec.match_file(path):
                return True
            if len(paths) > 1 and any(
                p.include is False and p.match_file(path) for p in spec.patterns
            ):
                return False
        return False

    def __call__(self, rel_path: str) -> Optional[str]:
        relative = Path(rel_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise click.UsageError(f"Expected a scan-relative file path: {rel_path}")
        candidate = self.root / relative
        rule = None
        if self._cli and self._matches("--ignore", self._cli,
                                       [p + relative.as_posix() for p in self._prefixes]):
            rule = "--ignore pattern"
        for path, spec in self.load_directory(candidate.parent):
            paths = [candidate.relative_to(path.parent).as_posix()]
            # Keep exclusions that relied on the old scan-relative behavior.
            if path.parent != self.root and self.root.is_relative_to(path.parent):
                paths.append(relative.as_posix())
            if self._matches(str(path), spec, paths):
                rule = ".clausiignore"
        return rule

    def warn_unmatched(self) -> None:
        for source, patterns in self._unmatched.items():
            for pattern in patterns:
                console.print(f"Warning: {source} pattern {pattern.pattern!r} matched no files in this scan.",
                              markup=False, highlight=False)


def build_ignore_matcher(project_path: str, ignore_patterns: Optional[List[str]] = None):
    """Return a callable that checks paths before the scanner reads any content."""
    validate_scan_root(project_path)
    return _IgnoreMatcher(Path(os.path.abspath(project_path)), ignore_patterns or [])


def filter_ignored_files_with_manifest(
    files: List[Dict[str, str]], project_path: str,
    ignore_patterns: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """Filter ignored files, also returning what was ignored and by which rule."""
    ignored_manifest: List[Dict[str, str]] = []
    matcher = build_ignore_matcher(project_path, ignore_patterns)

    filtered_files = []
    for file_info in files:
        file_path = str(Path(file_info["path"]))
        rule = matcher(file_path)
        if rule:
            ignored_manifest.append({"path": file_path, "rule": rule})
            console.print(f"[dim]Ignoring {file_path} (matches {rule})[/dim]")
        else:
            filtered_files.append(file_info)

    matcher.warn_unmatched()
    ignored_count = len(files) - len(filtered_files)
    if ignored_count > 0:
        console.print(
            f"[green]Ignored {ignored_count} file"
            f"{'' if ignored_count == 1 else 's'} by ignore rules[/green]"
        )

    return filtered_files, ignored_manifest


def filter_ignored_files(files: List[Dict[str, str]], project_path: str,
                         ignore_patterns: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Filter out files that match ignore patterns."""
    filtered, _ = filter_ignored_files_with_manifest(files, project_path, ignore_patterns)
    return filtered
