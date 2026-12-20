from __future__ import annotations

import argparse
import pathlib
import re
import shutil
import subprocess
from collections.abc import Sequence

__all__ = [
    'ARXIV_FOUR_PASS_MESSAGE',
    'IMAGE_EXTENSIONS',
    'remove_useless_files',
    'replace_between_indices',
    'remove_commented_lines',
    'find_root_tex',
    'fuse_texs',
    'extract_graphicspaths',
    'move_figures',
    'add_arxiv_message',
    'add_pdfoutput',
    'rm_dirs',
    'detect_bib_tool',
    'prepare_directory',
    'compile_and_collect',
    'main',
]

ARXIV_FOUR_PASS_MESSAGE = r'\typeout{get arXiv to do 4 passes: Label(s) may have changed. Rerun}'

IMAGE_EXTENSIONS: tuple[str, ...] = (
    '.pdf', '.png', '.jpg', '.jpeg', '.mps', '.eps',
    '.PDF', '.PNG', '.JPG', '.JPEG', '.EPS',
)

_PROTECTED_ENVS = frozenset({'verbatim', 'verbatim*', 'lstlisting', 'minted', 'comment'})
_BEGIN_ENV_RE = re.compile(r'\\begin\{(verbatim\*?|lstlisting|minted|comment)\}')
_VERB_RE = re.compile(r'\\verb\*?(?![a-zA-Z])')


def _read_text(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        return path.read_text(encoding='latin-1')


def _write_text(path: pathlib.Path, content: str) -> None:
    path.write_text(content, encoding='utf-8')


def _scan_tex(tex_source: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Scan LaTeX source and return (protected_spans, comment_spans).

    - protected_spans cover verbatim-like environments (verbatim, verbatim*,
      lstlisting, minted, comment) and inline \\verb constructs.
    - comment_spans cover unescaped % comments outside protected spans,
      from the '%' character up to (not including) the line ending.
    """
    protected_spans: list[tuple[int, int]] = []
    comment_spans: list[tuple[int, int]] = []

    n = len(tex_source)
    i = 0
    in_env: str | None = None
    env_start = 0

    while i < n:
        if in_env is not None:
            end_marker = f'\\end{{{in_env}}}'
            end_idx = tex_source.find(end_marker, i)
            if end_idx == -1:
                protected_spans.append((env_start, n))
                break
            i = end_idx + len(end_marker)
            protected_spans.append((env_start, i))
            in_env = None
            continue

        ch = tex_source[i]
        if ch == '\\':
            if i + 1 < n and tex_source[i + 1] in ('\\', '%'):
                i += 2
                continue

            env_match = _BEGIN_ENV_RE.match(tex_source, i)
            if env_match is not None:
                in_env = env_match.group(1)
                env_start = i
                i = env_match.end()
                continue

            verb_match = _VERB_RE.match(tex_source, i)
            if verb_match is not None:
                delim_idx = verb_match.end()
                if delim_idx < n and tex_source[delim_idx] not in ('\n', '\r'):
                    delim = tex_source[delim_idx]
                    line_end = tex_source.find('\n', delim_idx + 1)
                    if line_end == -1:
                        line_end = n
                    close_idx = tex_source.find(delim, delim_idx + 1, line_end)
                    if close_idx != -1:
                        protected_spans.append((i, close_idx + 1))
                        i = close_idx + 1
                        continue
            i += 1
        elif ch == '%':
            line_end = tex_source.find('\n', i)
            if line_end == -1:
                line_end = n
            elif line_end > i and tex_source[line_end - 1] == '\r':
                line_end -= 1
            comment_spans.append((i, line_end))
            i = line_end
        else:
            i += 1

    return protected_spans, comment_spans


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _in_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    lo, hi = 0, len(spans) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        s, e = spans[mid]
        if s <= pos < e:
            return True
        if pos < s:
            hi = mid - 1
        else:
            lo = mid + 1
    return False


def _read_balanced_group(
    text: str,
    start: int,
    open_ch: str,
    close_ch: str,
) -> tuple[int, int] | None:
    """Read a balanced delimiter group starting at text[start] == open_ch.

    Skips escaped characters and LaTeX '%' comments inside the group.
    Returns (content_start, close_index) where text[content_start:close_index]
    is the inner content, or None if unbalanced.
    """
    if start >= len(text) or text[start] != open_ch:
        return None
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '\\' and i + 1 < n:
            i += 2
            continue
        if ch == '%':
            line_end = text.find('\n', i)
            if line_end == -1:
                return None
            i = line_end + 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return (start + 1, i)
        i += 1
    return None


def _skip_ws_and_comments(
    text: str,
    pos: int,
    ignored_spans: list[tuple[int, int]],
) -> int:
    n = len(text)
    while pos < n:
        if text[pos].isspace():
            pos += 1
            continue
        if text[pos] == '%' and _in_spans(pos, ignored_spans):
            line_end = text.find('\n', pos)
            if line_end == -1:
                return n
            pos = line_end + 1
            continue
        break
    return pos


def remove_useless_files(dir_path: pathlib.Path, root_stem: str = 'root') -> None:
    git_dir = dir_path / '.git'
    if git_dir.is_symlink():
        git_dir.unlink()
    elif git_dir.is_dir():
        shutil.rmtree(git_dir, ignore_errors=True)

    files_to_remove = [
        '*.aux', '*.log', '*.bbl', '*.blg', '*.bcf', '*.run.xml',
        '*.fdb_latexmk', '*.fls', '*.out', '*.synctex.gz',
        '*.toc', '*.lof', '*.lot', '*.nav', '*.snm', '*.vrb',
        '*-blx.bib', f'{root_stem}.pdf', '.DS_Store', 'Thumbs.db',
    ]
    for pattern in files_to_remove:
        for f in dir_path.rglob(pattern):
            if f.is_file() or f.is_symlink():
                f.unlink()


def replace_between_indices(s: str, start_index: int, end_index: int, replacement: str) -> str:
    prefix = s[:start_index]
    suffix = s[end_index:]
    return prefix + replacement + suffix


def remove_commented_lines(tex_source: str) -> str:
    """Remove LaTeX comments while preserving escaped \\% and verbatim blocks.

    - Full-line comments (including indented ones) are removed entirely.
    - Inline comments preceded by whitespace have the whitespace and comment
      removed; inline comments immediately following a token keep a bare '%'
      to preserve LaTeX newline suppression.
    """
    _, comment_spans = _scan_tex(tex_source)
    if not comment_spans:
        return tex_source

    out: list[str] = []
    cursor = 0
    n = len(tex_source)

    for c_start, c_end in comment_spans:
        line_start = tex_source.rfind('\n', 0, c_start) + 1
        prefix_on_line = tex_source[line_start:c_start]

        if prefix_on_line.strip() == '':
            # Full-line comment (possibly indented): drop the whole line including its newline.
            drop_start = line_start
            drop_end = c_end
            if drop_end < n and tex_source[drop_end] == '\r':
                drop_end += 1
            if drop_end < n and tex_source[drop_end] == '\n':
                drop_end += 1
            elif drop_start > 0 and drop_end == n and tex_source[drop_start - 1] == '\n':
                # Comment was on the final line without trailing newline: also drop preceding newline.
                drop_start -= 1
                if drop_start > 0 and tex_source[drop_start - 1] == '\r':
                    drop_start -= 1

            if drop_start >= cursor:
                out.append(tex_source[cursor:drop_start])
            cursor = drop_end
        else:
            # Inline comment.
            if tex_source[c_start - 1] in (' ', '\t'):
                trim_start = c_start
                while trim_start > line_start and tex_source[trim_start - 1] in (' ', '\t'):
                    trim_start -= 1
                out.append(tex_source[cursor:trim_start])
                cursor = c_end
            else:
                # Keep bare '%' to preserve newline-suppression semantics.
                out.append(tex_source[cursor:c_start + 1])
                cursor = c_end

    out.append(tex_source[cursor:])
    return ''.join(out)


def find_root_tex(dir_path: pathlib.Path, root_name: str | None = None) -> pathlib.Path:
    """Locate the root .tex file inside dir_path."""
    if root_name is not None:
        candidate = dir_path / root_name
        if candidate.is_file():
            return candidate
        if not root_name.endswith('.tex'):
            candidate_tex = dir_path / f'{root_name}.tex'
            if candidate_tex.is_file():
                return candidate_tex
        raise FileNotFoundError(f'Expected to find {root_name} in {dir_path}')

    for default_name in ('root.tex', 'main.tex'):
        candidate = dir_path / default_name
        if candidate.is_file():
            return candidate

    docclass_re = re.compile(r'\\documentclass(?:\s*\[[^\]]*\])?\s*\{')
    candidates: list[pathlib.Path] = []
    for tex_file in sorted(dir_path.glob('*.tex')):
        content = _read_text(tex_file)
        protected, comments = _scan_tex(content)
        ignored = _merge_spans(protected + comments)
        for m in docclass_re.finditer(content):
            if not _in_spans(m.start(), ignored):
                candidates.append(tex_file)
                break

    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        names = ', '.join(p.name for p in candidates)
        raise ValueError(
            f'Multiple candidate root .tex files found in {dir_path}: {names}. '
            f'Specify one with --root.'
        )

    raise FileNotFoundError(
        f'Expected to find root.tex (or a .tex file with \\documentclass) in {dir_path}'
    )


def _resolve_tex_include(
    raw_path: str,
    dir_path: pathlib.Path,
    current_dir: pathlib.Path,
    explicit_base: pathlib.Path | None = None,
) -> pathlib.Path:
    cleaned = raw_path.strip().strip('"')
    search_bases: list[pathlib.Path] = []
    if explicit_base is not None:
        search_bases.append(explicit_base)
    if dir_path not in search_bases:
        search_bases.append(dir_path)
    if current_dir not in search_bases:
        search_bases.append(current_dir)

    for base in search_bases:
        direct = base / cleaned
        if direct.is_file():
            return direct
        with_tex = base / f'{cleaned}.tex'
        if with_tex.is_file():
            return with_tex

    searched = ', '.join(str(b) for b in search_bases)
    raise FileNotFoundError(f"Could not find included TeX file '{cleaned}' (searched in {searched})")


def _extract_subfile_body(content: str) -> str:
    """For subfiles-package files, extract content between \\begin{document} and \\end{document}."""
    protected, comments = _scan_tex(content)
    ignored = _merge_spans(protected + comments)

    begin_match = None
    for m in re.finditer(r'\\begin\{document\}', content):
        if not _in_spans(m.start(), ignored):
            begin_match = m
            break
    if begin_match is None:
        return content

    end_match = None
    for m in re.finditer(r'\\end\{document\}', content):
        if not _in_spans(m.start(), ignored) and m.start() >= begin_match.end():
            end_match = m

    if end_match is None:
        return content[begin_match.end():].strip()
    return content[begin_match.end():end_match.start()].strip()


def _iter_includegraphics(
    tex_source: str,
    ignored_spans: list[tuple[int, int]],
) -> list[tuple[int, int, str]]:
    """Return list of (arg_start, arg_end, raw_arg) for all active \\includegraphics calls."""
    matches: list[tuple[int, int, str]] = []
    cmd_re = re.compile(r'\\includegraphics\*?(?![a-zA-Z])')

    for m in cmd_re.finditer(tex_source):
        if _in_spans(m.start(), ignored_spans):
            continue
        pos = _skip_ws_and_comments(tex_source, m.end(), ignored_spans)
        if pos < len(tex_source) and tex_source[pos] == '[':
            opt = _read_balanced_group(tex_source, pos, '[', ']')
            if opt is None:
                continue
            pos = _skip_ws_and_comments(tex_source, opt[1] + 1, ignored_spans)
        if pos < len(tex_source) and tex_source[pos] == '{':
            arg = _read_balanced_group(tex_source, pos, '{', '}')
            if arg is None:
                continue
            arg_start, arg_end = arg
            raw_arg = tex_source[arg_start:arg_end]
            if '#' in raw_arg:
                continue
            matches.append((arg_start, arg_end, raw_arg))

    return matches


def _rewrite_relative_figures(
    tex_source: str,
    dir_path: pathlib.Path,
    local_dir: pathlib.Path,
) -> str:
    """Rewrite figure paths relative to local_dir into dir_path-relative POSIX paths."""
    if local_dir.resolve() == dir_path.resolve():
        return tex_source

    protected, comments = _scan_tex(tex_source)
    ignored = _merge_spans(protected + comments)
    matches = _iter_includegraphics(tex_source, ignored)
    if not matches:
        return tex_source

    dir_resolved = dir_path.resolve()
    replacements: list[tuple[int, int, str]] = []
    for arg_start, arg_end, raw_arg in matches:
        ref = raw_arg.strip().strip('"')
        # Only rewrite if the file resolves under local_dir (not already under dir_path).
        resolved = _find_figure_in_dirs(ref, [local_dir])
        if resolved is None:
            continue
        if _find_figure_in_dirs(ref, [dir_path]) is not None:
            continue
        try:
            rel = resolved.relative_to(dir_resolved).as_posix()
            replacements.append((arg_start, arg_end, rel))
        except ValueError:
            continue

    for start, end, repl in reversed(replacements):
        tex_source = replace_between_indices(tex_source, start, end, repl)
    return tex_source


_INCLUDE_CMD_RE = re.compile(r'\\(input|include|subfile|subimport|import)(?![a-zA-Z])')


def fuse_texs(
    dir_path: pathlib.Path,
    tex_source: str,
    *,
    current_dir: pathlib.Path | None = None,
    root_file: pathlib.Path | None = None,
    _active_stack: set[pathlib.Path] | None = None,
    _fused_files: set[pathlib.Path] | None = None,
    _unlink_at_end: bool = True,
) -> str:
    """Recursively inline \\input, \\include, \\subfile, \\import, and \\subimport files.

    - Ignores commented-out commands and verbatim environments.
    - Detects circular includes (including self-inclusion of root_file).
    - Supports repeated includes of the same file (files are unlinked only after
      all expansions finish).
    """
    if current_dir is None:
        current_dir = dir_path
    if _active_stack is None:
        _active_stack = {root_file.resolve()} if root_file is not None else set()
    if _fused_files is None:
        _fused_files = set()

    protected, comments = _scan_tex(tex_source)
    ignored = _merge_spans(protected + comments)

    # Collect all active include directives in forward order.
    directives: list[tuple[int, int, str, str | None, str]] = []
    for m in _INCLUDE_CMD_RE.finditer(tex_source):
        if _in_spans(m.start(), ignored):
            continue
        cmd = m.group(1)
        pos = _skip_ws_and_comments(tex_source, m.end(), ignored)
        if pos >= len(tex_source) or tex_source[pos] != '{':
            continue
        first = _read_balanced_group(tex_source, pos, '{', '}')
        if first is None:
            continue
        first_arg = tex_source[first[0]:first[1]]

        if cmd in ('import', 'subimport'):
            pos2 = _skip_ws_and_comments(tex_source, first[1] + 1, ignored)
            if pos2 >= len(tex_source) or tex_source[pos2] != '{':
                continue
            second = _read_balanced_group(tex_source, pos2, '{', '}')
            if second is None:
                continue
            second_arg = tex_source[second[0]:second[1]]
            if '#' in first_arg or '#' in second_arg:
                continue
            directives.append((m.start(), second[1] + 1, cmd, first_arg, second_arg))
        else:
            if '#' in first_arg:
                continue
            directives.append((m.start(), first[1] + 1, cmd, None, first_arg))

    replacements: list[tuple[int, int, str]] = []
    for span_start, span_end, cmd, import_dir, target in directives:
        explicit_base: pathlib.Path | None = None
        if cmd == 'import' and import_dir is not None:
            explicit_base = dir_path / import_dir.strip()
        elif cmd == 'subimport' and import_dir is not None:
            explicit_base = current_dir / import_dir.strip()

        include_path = _resolve_tex_include(target, dir_path, current_dir, explicit_base)
        resolved = include_path.resolve()

        if resolved in _active_stack:
            raise ValueError(f'Circular TeX inclusion detected: {include_path}')

        content = _read_text(include_path)
        if cmd == 'subfile':
            content = _extract_subfile_body(content)

        child_dir = explicit_base if explicit_base is not None else include_path.parent
        if cmd in ('import', 'subimport', 'subfile'):
            content = _rewrite_relative_figures(content, dir_path, child_dir)

        content = fuse_texs(
            dir_path,
            content,
            current_dir=child_dir,
            _active_stack=_active_stack | {resolved},
            _fused_files=_fused_files,
            _unlink_at_end=False,
        )

        if cmd == 'include':
            replacement = f'\\clearpage\n{content}\n\\clearpage\n'
        else:
            replacement = content + '\n\n'

        _fused_files.add(resolved)
        replacements.append((span_start, span_end, replacement))

    for span_start, span_end, replacement in reversed(replacements):
        tex_source = replace_between_indices(tex_source, span_start, span_end, replacement)

    if _unlink_at_end:
        dir_resolved = dir_path.resolve()
        for fused in _fused_files:
            try:
                fused.relative_to(dir_resolved)
            except ValueError:
                continue
            if fused.exists():
                fused.unlink()

    return tex_source


def extract_graphicspaths(tex_source: str, dir_path: pathlib.Path) -> list[pathlib.Path]:
    """Extract directory paths declared via \\graphicspath{{dir1/}{dir2/}}."""
    protected, comments = _scan_tex(tex_source)
    ignored = _merge_spans(protected + comments)
    paths: list[pathlib.Path] = []
    cmd_re = re.compile(r'\\graphicspath(?![a-zA-Z])')

    for m in cmd_re.finditer(tex_source):
        if _in_spans(m.start(), ignored):
            continue
        pos = _skip_ws_and_comments(tex_source, m.end(), ignored)
        outer = _read_balanced_group(tex_source, pos, '{', '}')
        if outer is None:
            continue
        inner_pos = outer[0]
        outer_end = outer[1]
        while inner_pos < outer_end:
            inner_pos = _skip_ws_and_comments(tex_source, inner_pos, ignored)
            if inner_pos >= outer_end:
                break
            if tex_source[inner_pos] == '{':
                entry = _read_balanced_group(tex_source, inner_pos, '{', '}')
                if entry is None:
                    break
                entry_str = tex_source[entry[0]:entry[1]].strip()
                if entry_str:
                    paths.append(dir_path / entry_str)
                inner_pos = entry[1] + 1
            else:
                inner_pos += 1

    return paths


def _find_figure_in_dirs(
    ref: str,
    search_dirs: Sequence[pathlib.Path],
) -> pathlib.Path | None:
    candidates_raw = [ref]
    # Handle grffile-style braces around stems with dots/spaces, e.g. {my.fig}.pdf
    if '{' in ref or '}' in ref:
        unbraced = ref.replace('{', '').replace('}', '')
        if unbraced != ref:
            candidates_raw.append(unbraced)

    for candidate_ref in candidates_raw:
        for base in search_dirs:
            direct = base / candidate_ref
            if direct.is_file():
                return direct.resolve()
        for base in search_dirs:
            for ext in IMAGE_EXTENSIONS:
                with_ext = base / f'{candidate_ref}{ext}'
                if with_ext.is_file():
                    return with_ext.resolve()
    return None


def _is_ignored_figure(
    raw_ref: str,
    fig_path: pathlib.Path,
    dir_path: pathlib.Path,
    ignored_lower: set[str],
) -> bool:
    if not ignored_lower:
        return False
    checks = {
        raw_ref.strip().strip('"').lower(),
        pathlib.Path(raw_ref.strip().strip('"')).name.lower(),
        fig_path.name.lower(),
        fig_path.stem.lower(),
    }
    try:
        checks.add(fig_path.relative_to(dir_path.resolve()).as_posix().lower())
    except ValueError:
        pass
    return bool(checks & ignored_lower)


def _choose_unique_figname(
    fig_path: pathlib.Path,
    dir_path: pathlib.Path,
    claimed_dests: dict[str, pathlib.Path],
) -> str:
    """Choose a flattened, underscore-free destination filename without collisions."""
    dir_resolved = dir_path.resolve()
    suffix = fig_path.suffix.replace('_', '')
    base_stem = fig_path.stem.replace('_', '') or 'fig'

    def _is_available(name: str) -> bool:
        key = name.lower()
        if key in claimed_dests and claimed_dests[key] != fig_path:
            return False
        dest = dir_path / name
        if dest.exists() and dest.resolve() != fig_path:
            return False
        return True

    primary = f'{base_stem}{suffix}'
    if _is_available(primary):
        return primary

    # Try prefixing with sanitized parent directory names to stay descriptive.
    try:
        rel_parts = fig_path.relative_to(dir_resolved).parts[:-1]
    except ValueError:
        rel_parts = ()

    if rel_parts:
        prefix = '-'.join(p.replace('_', '') for p in rel_parts if p.replace('_', ''))
        if prefix:
            prefixed = f'{prefix}-{base_stem}{suffix}'
            if _is_available(prefixed):
                return prefixed

    counter = 1
    while True:
        candidate = f'{base_stem}-{counter}{suffix}'
        if _is_available(candidate):
            return candidate
        counter += 1


def move_figures(
    dir_path: pathlib.Path,
    tex_source: str,
    ignored_fignames: Sequence[str] = (),
    *,
    remove_comments: bool = True,
) -> str:
    """Flatten referenced figures into dir_path, stripping underscores safely.

    - Supports optional/missing [...] arguments, nested braces in options,
      starred \\includegraphics*, multiline commands, \\graphicspath, and
      extensionless image references.
    - Matches ignored_fignames case-insensitively.
    - Handles repeated references to the same image without crashing.
    - Disambiguates filename collisions instead of silently overwriting files.
    """
    if remove_comments:
        tex_source = remove_commented_lines(tex_source)

    protected, comments = _scan_tex(tex_source)
    ignored_spans = _merge_spans(protected + comments)

    graphics_dirs = extract_graphicspaths(tex_source, dir_path)
    search_dirs: list[pathlib.Path] = [dir_path] + [d for d in graphics_dirs if d != dir_path]

    ignored_lower = {name.lower() for name in ignored_fignames}
    matches = _iter_includegraphics(tex_source, ignored_spans)

    # Pass 1: resolve all figure references against the current filesystem state
    # before moving anything, so repeated or differently-spelled references to
    # the same image all resolve cleanly.
    resolved_matches: list[tuple[int, int, pathlib.Path]] = []
    for arg_start, arg_end, raw_arg in matches:
        ref = raw_arg.strip().strip('"')
        fig_path = _find_figure_in_dirs(ref, search_dirs)
        if fig_path is None:
            if (
                ref.lower() in ignored_lower
                or pathlib.Path(ref).name.lower() in ignored_lower
            ):
                continue
            searched = ', '.join(str(d) for d in search_dirs)
            raise FileNotFoundError(f"Could not find figure '{ref}' (searched in {searched})")

        if _is_ignored_figure(raw_arg, fig_path, dir_path, ignored_lower):
            continue

        resolved_matches.append((arg_start, arg_end, fig_path))

    # Pass 2: choose collision-free destination names and move each unique file once.
    moved_map: dict[pathlib.Path, str] = {}
    claimed_dests: dict[str, pathlib.Path] = {}
    replacements: list[tuple[int, int, str]] = []

    for arg_start, arg_end, fig_path in resolved_matches:
        if fig_path in moved_map:
            final_name = moved_map[fig_path]
        else:
            final_name = _choose_unique_figname(fig_path, dir_path, claimed_dests)
            fig_out_path = dir_path / final_name
            if fig_out_path.resolve() != fig_path:
                shutil.move(str(fig_path), str(fig_out_path))
            moved_map[fig_path] = final_name
            claimed_dests[final_name.lower()] = fig_path

        replacements.append((arg_start, arg_end, final_name))

    # Pass 3: rewrite references in reverse index order.
    for arg_start, arg_end, final_name in reversed(replacements):
        tex_source = replace_between_indices(tex_source, arg_start, arg_end, final_name)

    return tex_source


def add_arxiv_message(tex_source: str) -> str:
    """Insert arXiv's 4-pass \\typeout trigger immediately before \\end{document}."""
    protected, comments = _scan_tex(tex_source)
    ignored = _merge_spans(protected + comments)

    # Avoid duplicating if already present in active code.
    idx = tex_source.find(ARXIV_FOUR_PASS_MESSAGE)
    while idx != -1:
        if not _in_spans(idx, ignored):
            return tex_source
        idx = tex_source.find(ARXIV_FOUR_PASS_MESSAGE, idx + 1)

    end_doc_pos: int | None = None
    for m in re.finditer(r'\\end\{document\}', tex_source):
        if not _in_spans(m.start(), ignored):
            end_doc_pos = m.start()

    if end_doc_pos is not None:
        prefix = tex_source[:end_doc_pos]
        suffix = tex_source[end_doc_pos:]
        sep = '' if prefix.endswith('\n') or prefix == '' else '\n'
        return f'{prefix}{sep}{ARXIV_FOUR_PASS_MESSAGE}\n{suffix}'

    return tex_source + '\n' + ARXIV_FOUR_PASS_MESSAGE


def add_pdfoutput(tex_source: str) -> str:
    """Prepend \\pdfoutput=1 so arXiv compiles with pdflatex."""
    protected, comments = _scan_tex(tex_source)
    ignored = _merge_spans(protected + comments)
    for m in re.finditer(r'\\pdfoutput\s*=', tex_source):
        if not _in_spans(m.start(), ignored):
            return tex_source
    return '\\pdfoutput=1\n' + tex_source


def rm_dirs(dir_path: pathlib.Path) -> None:
    """Remove empty subdirectories inside dir_path (bottom-up), preserving non-empty ones."""
    subdirs = [
        p for p in dir_path.rglob('*')
        if p.is_dir() and not p.is_symlink()
    ]
    subdirs.sort(key=lambda p: len(p.parts), reverse=True)
    for subdir in subdirs:
        try:
            if not any(subdir.iterdir()):
                subdir.rmdir()
        except OSError:
            pass


def detect_bib_tool(dir_path: pathlib.Path, root_stem: str) -> str | None:
    """Detect whether the compiled document uses biber, bibtex, or neither."""
    if (dir_path / f'{root_stem}.bcf').is_file():
        return 'biber'
    aux_path = dir_path / f'{root_stem}.aux'
    if aux_path.is_file():
        aux_content = _read_text(aux_path)
        if r'\bibdata{' in aux_content:
            return 'bibtex'
    return None


def prepare_directory(
    src_dir: pathlib.Path,
    dst_dir: pathlib.Path,
    force: bool = False,
) -> None:
    """Copy src_dir into dst_dir safely, handling --force, empty dirs, and nested dst_dir."""
    if not src_dir.exists():
        raise FileNotFoundError(f'Source directory does not exist: {src_dir}')
    if not src_dir.is_dir():
        raise NotADirectoryError(f'Source path is not a directory: {src_dir}')

    src_resolved = src_dir.resolve()
    dst_resolved = dst_dir.resolve()

    if dst_resolved == src_resolved or dst_resolved in src_resolved.parents:
        raise ValueError(
            f'Destination directory ({dst_dir}) cannot be the same as or a parent of '
            f'source directory ({src_dir})'
        )

    if dst_dir.exists() or dst_dir.is_symlink():
        if force:
            if dst_dir.is_symlink() or dst_dir.is_file():
                dst_dir.unlink()
            else:
                shutil.rmtree(dst_dir)
        else:
            if dst_dir.is_file() or dst_dir.is_symlink() or any(dst_dir.iterdir()):
                raise FileExistsError(f'{dst_dir} already exists, use -f to force delete')

    def _ignore(dirpath: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        base = pathlib.Path(dirpath)
        for name in names:
            if name == '.git':
                ignored.add(name)
                continue
            try:
                if (base / name).resolve() == dst_resolved:
                    ignored.add(name)
            except OSError:
                pass
        return ignored

    shutil.copytree(src_dir, dst_dir, ignore=_ignore, dirs_exist_ok=True)


def _run_tool(cmd: Sequence[str], cwd: pathlib.Path) -> None:
    if shutil.which(cmd[0]) is None:
        raise FileNotFoundError(f"Required command '{cmd[0]}' was not found in PATH")
    subprocess.run(list(cmd), cwd=str(cwd), check=True)


def compile_and_collect(
    dst_dir: pathlib.Path,
    root: pathlib.Path,
    out_archive: str,
    bib_tool: str = 'auto',
) -> pathlib.Path:
    """Compile the LaTeX document and package it with arxiv-collector."""
    work_dir = root.parent
    pdflatex_cmd = ['pdflatex', '-interaction=nonstopmode', root.name]
    _run_tool(pdflatex_cmd, cwd=work_dir)

    if bib_tool == 'auto':
        chosen_bib = detect_bib_tool(work_dir, root.stem)
    elif bib_tool == 'none':
        chosen_bib = None
    else:
        chosen_bib = bib_tool

    if chosen_bib is not None:
        _run_tool([chosen_bib, root.stem], cwd=work_dir)
        _run_tool(pdflatex_cmd, cwd=work_dir)
        _run_tool(pdflatex_cmd, cwd=work_dir)
    else:
        _run_tool(pdflatex_cmd, cwd=work_dir)

    _run_tool(['arxiv-collector', root.name], cwd=work_dir)

    arxiv_tar = work_dir / 'arxiv.tar.gz'
    out_path = dst_dir / out_archive
    if not arxiv_tar.exists():
        raise FileNotFoundError(f'Expected arxiv-collector to create {arxiv_tar}')
    if arxiv_tar.resolve() != out_path.resolve():
        shutil.move(str(arxiv_tar), str(out_path))
    return out_path


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description='Publish arXiv papers')
    parser.add_argument('src_dir', type=str, help='source directory')
    parser.add_argument('dst_dir', type=str, help='destination directory')
    parser.add_argument(
        '--root', '-r',
        type=str,
        default=None,
        help='root .tex filename (default: root.tex, main.tex, or auto-detect)',
    )
    parser.add_argument(
        '--ignore-img',
        type=str,
        nargs='+',
        help='ignored image names or relative paths (case-insensitive)',
        default=[],
    )
    parser.add_argument(
        '-f', '--force',
        action='store_true',
        help='delete dst_dir if it exists',
    )
    parser.add_argument(
        '--keep-comments',
        action='store_true',
        help='preserve LaTeX comments instead of stripping them',
    )
    parser.add_argument(
        '--pdfoutput',
        action='store_true',
        help='prepend \\pdfoutput=1 to force pdflatex on arXiv',
    )
    parser.add_argument(
        '--bib-tool',
        choices=('auto', 'biber', 'bibtex', 'none'),
        default='auto',
        help='bibliography tool to run (default: auto)',
    )
    parser.add_argument(
        '--no-compile',
        action='store_true',
        help='skip running pdflatex, bibliography tools, and arxiv-collector',
    )
    parser.add_argument(
        '-o', '--output',
        type=str,
        default=None,
        help='output archive filename inside dst_dir (default: <dst_dir>.tar.gz)',
    )
    args = parser.parse_args(argv)

    src_dir = pathlib.Path(args.src_dir)
    dst_dir = pathlib.Path(args.dst_dir)

    prepare_directory(src_dir, dst_dir, force=args.force)

    root = find_root_tex(dst_dir, root_name=args.root)
    work_dir = root.parent
    remove_useless_files(dst_dir, root_stem=root.stem)

    tex_source = _read_text(root)
    tex_source = fuse_texs(work_dir, tex_source, root_file=root)
    tex_source = move_figures(
        work_dir,
        tex_source,
        args.ignore_img,
        remove_comments=not args.keep_comments,
    )
    if args.pdfoutput:
        tex_source = add_pdfoutput(tex_source)
    tex_source = add_arxiv_message(tex_source)

    _write_text(root, tex_source)
    rm_dirs(dst_dir)

    if not args.no_compile:
        archive_stem = dst_dir.resolve().name or 'arxiv'
        out_archive = args.output or f'{archive_stem}.tar.gz'
        compile_and_collect(dst_dir, root, out_archive, bib_tool=args.bib_tool)


if __name__ == '__main__':
    main()
