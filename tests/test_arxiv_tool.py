import pathlib
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from unittest import mock

import arxiv_tool


def _make_minimal_png(path: pathlib.Path) -> None:
    """Write a valid 1x1 RGB PNG file so pdflatex can embed it."""
    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        body = chunk_type + data
        crc = zlib.crc32(body) & 0xFFFFFFFF
        return struct.pack('>I', len(data)) + body + struct.pack('>I', crc)

    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = b'\x00\xff\x00\x00'  # filter byte + 1 red pixel
    idat = zlib.compress(raw_scanline)
    png = (
        b'\x89PNG\r\n\x1a\n'
        + _chunk(b'IHDR', ihdr)
        + _chunk(b'IDAT', idat)
        + _chunk(b'IEND', b'')
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


class TestCommentHandling(unittest.TestCase):
    def test_removes_full_and_indented_comments(self) -> None:
        tex = (
            "Hello\n"
            "% top-level comment\n"
            "   % indented comment\n"
            "World\n"
        )
        self.assertEqual(arxiv_tool.remove_commented_lines(tex), "Hello\nWorld\n")

    def test_preserves_escaped_percent_and_inline_semantics(self) -> None:
        tex = (
            "Accuracy is 99\\% overall % inline note\n"
            "Tight% suppress newline\n"
            "Next\n"
        )
        expected = (
            "Accuracy is 99\\% overall\n"
            "Tight%\n"
            "Next\n"
        )
        self.assertEqual(arxiv_tool.remove_commented_lines(tex), expected)

    def test_preserves_verbatim_and_verb(self) -> None:
        tex = (
            "\\begin{verbatim}\n"
            "% keep verbatim comment\n"
            "\\input{not_a_file}\n"
            "\\end{verbatim}\n"
            "Code \\verb|% not a comment| here % real comment\n"
        )
        expected = (
            "\\begin{verbatim}\n"
            "% keep verbatim comment\n"
            "\\input{not_a_file}\n"
            "\\end{verbatim}\n"
            "Code \\verb|% not a comment| here\n"
        )
        self.assertEqual(arxiv_tool.remove_commented_lines(tex), expected)

    def test_commented_begin_verbatim_does_not_open_verbatim(self) -> None:
        tex = (
            "% \\begin{verbatim}\n"
            "% still a comment\n"
            "Real line\n"
        )
        self.assertEqual(arxiv_tool.remove_commented_lines(tex), "Real line\n")


class TestFuseTexs(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_nested_inputs_and_dotted_filenames(self) -> None:
        (self.dir / 'sec' / 'sub').mkdir(parents=True)
        (self.dir / 'sec' / '1.intro.tex').write_text(
            'Intro \\input{sec/sub/2.detail}', encoding='utf-8'
        )
        (self.dir / 'sec' / 'sub' / '2.detail.tex').write_text(
            'Deep detail', encoding='utf-8'
        )
        src = '\\begin{document}\n\\input{sec/1.intro}\n\\end{document}\n'
        fused = arxiv_tool.fuse_texs(self.dir, src)
        self.assertIn('Intro Deep detail', fused)
        self.assertFalse((self.dir / 'sec' / '1.intro.tex').exists())
        self.assertFalse((self.dir / 'sec' / 'sub' / '2.detail.tex').exists())

    def test_greedy_same_line_and_duplicate_inputs(self) -> None:
        (self.dir / 'a.tex').write_text('Alpha', encoding='utf-8')
        (self.dir / 'b.tex').write_text('Beta', encoding='utf-8')
        src = '\\input{a} and \\input{b} and \\input{a} \\textbf{ok}'
        fused = arxiv_tool.fuse_texs(self.dir, src)
        self.assertIn('Alpha', fused)
        self.assertIn('Beta', fused)
        self.assertEqual(fused.count('Alpha'), 2)
        self.assertIn('\\textbf{ok}', fused)
        self.assertFalse((self.dir / 'a.tex').exists())

    def test_ignores_commented_and_verbatim_inputs(self) -> None:
        src = (
            "% \\input{missing_commented}\n"
            "   % \\input{indented_missing}\n"
            "\\begin{verbatim}\n"
            "\\input{verbatim_missing}\n"
            "\\end{verbatim}\n"
            "\\newcommand{\\myin}[1]{\\input{#1}}\n"
            "Body\n"
        )
        fused = arxiv_tool.fuse_texs(self.dir, src)
        self.assertEqual(fused, src)

    def test_non_tex_extension_preserved(self) -> None:
        (self.dir / 'figs').mkdir()
        (self.dir / 'figs' / 'plot.tikz').write_text('% tikz\n\\draw (0,0)--(1,1);', encoding='utf-8')
        fused = arxiv_tool.fuse_texs(self.dir, '\\input{figs/plot.tikz}')
        self.assertIn('\\draw (0,0)--(1,1);', fused)
        self.assertFalse((self.dir / 'figs' / 'plot.tikz').exists())

    def test_include_subfile_import_and_subimport(self) -> None:
        (self.dir / 'ch1' / 'sub').mkdir(parents=True)
        (self.dir / 'inc.tex').write_text('Included', encoding='utf-8')
        (self.dir / 'sub.tex').write_text(
            '\\documentclass[root.tex]{subfiles}\n'
            '\\begin{document}\nSubfileBody\n\\end{document}\n',
            encoding='utf-8',
        )
        _make_minimal_png(self.dir / 'ch1' / 'sub' / 'deep_fig.png')
        (self.dir / 'ch1' / 'part.tex').write_text(
            'Ch1 \\subimport{sub/}{leaf}', encoding='utf-8'
        )
        (self.dir / 'ch1' / 'sub' / 'leaf.tex').write_text(
            'Leaf \\includegraphics{deep_fig.png}', encoding='utf-8'
        )

        src = (
            '\\include{inc}\n'
            '\\subfile{sub}\n'
            '\\import{ch1/}{part}\n'
        )
        fused = arxiv_tool.fuse_texs(self.dir, src)
        self.assertIn('\\clearpage\nIncluded', fused)
        self.assertIn('SubfileBody', fused)
        self.assertNotIn('\\documentclass[root.tex]{subfiles}', fused)
        self.assertIn('\\includegraphics{ch1/sub/deep_fig.png}', fused)

    def test_circular_include_raises(self) -> None:
        (self.dir / 'a.tex').write_text('\\input{b}', encoding='utf-8')
        (self.dir / 'b.tex').write_text('\\input{a}', encoding='utf-8')
        with self.assertRaises(ValueError):
            arxiv_tool.fuse_texs(self.dir, '\\input{a}')

    def test_self_include_of_root_raises(self) -> None:
        root = self.dir / 'root.tex'
        root.write_text('\\input{root}', encoding='utf-8')
        with self.assertRaises(ValueError):
            arxiv_tool.fuse_texs(self.dir, root.read_text(encoding='utf-8'), root_file=root)
        self.assertTrue(root.exists())


class TestMoveFigures(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_no_options_nested_braces_same_line_and_extensionless(self) -> None:
        _make_minimal_png(self.dir / 'figs' / 'nested' / 'fig_one.png')
        _make_minimal_png(self.dir / 'figs' / 'fig_two.png')
        tex = (
            "\\graphicspath{{figs/}{figs/nested/}}\n"
            "\\includegraphics{fig_one} & "
            "\\includegraphics*[width=0.4\\linewidth, trim={1cm 2cm 3cm 4cm}, clip]{fig_two.png}\n"
            "\\includegraphics[\n"
            "  width=\\linewidth, % [commented bracket]\n"
            "]{fig_one}\n"
        )
        out = arxiv_tool.move_figures(self.dir, tex, [])
        self.assertIn('\\includegraphics{figone.png}', out)
        self.assertIn('clip]{figtwo.png}', out)
        self.assertEqual(out.count('figone.png'), 2)
        self.assertTrue((self.dir / 'figone.png').is_file())
        self.assertTrue((self.dir / 'figtwo.png').is_file())

    def test_collision_disambiguation_no_overwrite(self) -> None:
        (self.dir / 'sec1').mkdir()
        (self.dir / 'sec2').mkdir()
        (self.dir / 'sec1' / 'plot.png').write_bytes(b'PNG-ONE')
        (self.dir / 'sec2' / 'plot.png').write_bytes(b'PNG-TWO')
        (self.dir / 'a_b.png').write_bytes(b'PNG-AB-UNDER')
        (self.dir / 'ab.png').write_bytes(b'PNG-AB-PLAIN')

        tex = (
            "\\includegraphics{sec1/plot.png}\n"
            "\\includegraphics{sec2/plot.png}\n"
            "\\includegraphics{a_b.png}\n"
            "\\includegraphics{ab.png}\n"
        )
        out = arxiv_tool.move_figures(self.dir, tex, [])
        self.assertIn('\\includegraphics{plot.png}', out)
        self.assertIn('\\includegraphics{sec2-plot.png}', out)
        self.assertIn('\\includegraphics{ab-1.png}', out)
        self.assertIn('\\includegraphics{ab.png}', out)
        self.assertEqual((self.dir / 'plot.png').read_bytes(), b'PNG-ONE')
        self.assertEqual((self.dir / 'sec2-plot.png').read_bytes(), b'PNG-TWO')
        self.assertEqual((self.dir / 'ab-1.png').read_bytes(), b'PNG-AB-UNDER')
        self.assertEqual((self.dir / 'ab.png').read_bytes(), b'PNG-AB-PLAIN')

    def test_case_insensitive_ignore_img_and_subdir_preserved(self) -> None:
        (self.dir / 'keep').mkdir()
        (self.dir / 'keep' / 'Logo_Main.PNG').write_bytes(b'LOGO')
        tex = "\\includegraphics[width=1cm]{keep/Logo_Main.PNG}\n"
        out = arxiv_tool.move_figures(self.dir, tex, ['Logo_Main.PNG'])
        self.assertIn('keep/Logo_Main.PNG', out)
        self.assertTrue((self.dir / 'keep' / 'Logo_Main.PNG').is_file())
        arxiv_tool.rm_dirs(self.dir)
        # Non-empty dir holding the ignored image must NOT be deleted!
        self.assertTrue((self.dir / 'keep' / 'Logo_Main.PNG').is_file())


class TestArxivMessageAndRootDiscovery(unittest.TestCase):
    def test_typeout_inserted_before_end_document_and_idempotent(self) -> None:
        tex = "\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n"
        res = arxiv_tool.add_arxiv_message(tex)
        self.assertLess(res.index(arxiv_tool.ARXIV_FOUR_PASS_MESSAGE), res.index('\\end{document}'))
        self.assertEqual(arxiv_tool.add_arxiv_message(res), res)

    def test_pdfoutput_added_once(self) -> None:
        tex = "\\documentclass{article}\n"
        res = arxiv_tool.add_pdfoutput(tex)
        self.assertTrue(res.startswith('\\pdfoutput=1\n'))
        self.assertEqual(arxiv_tool.add_pdfoutput(res), res)

    def test_find_root_tex_fallback_and_autodetect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            (d / 'intro.tex').write_text('Just a section', encoding='utf-8')
            (d / 'paper.tex').write_text('\\documentclass{article}\n', encoding='utf-8')
            self.assertEqual(arxiv_tool.find_root_tex(d), d / 'paper.tex')

            (d / 'main.tex').write_text('\\documentclass{article}\n', encoding='utf-8')
            self.assertEqual(arxiv_tool.find_root_tex(d), d / 'main.tex')

            (d / 'root.tex').write_text('\\documentclass{article}\n', encoding='utf-8')
            self.assertEqual(arxiv_tool.find_root_tex(d), d / 'root.tex')


class TestDirectoryAndFilesystemSafety(unittest.TestCase):
    def test_prepare_directory_force_deletes_stale_and_allows_empty_dst(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / 'src'
            dst = base / 'dst'
            src.mkdir()
            (src / 'root.tex').write_text('\\documentclass{article}', encoding='utf-8')
            (src / '.git').mkdir()
            (src / '.git' / 'HEAD').write_text('ref: refs/heads/main', encoding='utf-8')

            # Empty existing dst without -f must succeed.
            dst.mkdir()
            arxiv_tool.prepare_directory(src, dst, force=False)
            self.assertTrue((dst / 'root.tex').is_file())
            self.assertFalse((dst / '.git').exists())

            # Non-empty dst without -f must fail.
            (dst / 'stale.txt').write_text('old', encoding='utf-8')
            with self.assertRaises(FileExistsError):
                arxiv_tool.prepare_directory(src, dst, force=False)

            # With -f, stale files must actually be deleted!
            arxiv_tool.prepare_directory(src, dst, force=True)
            self.assertFalse((dst / 'stale.txt').exists())
            self.assertTrue((dst / 'root.tex').is_file())

    def test_prepare_directory_dst_inside_src_and_rejects_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / 'paper'
            src.mkdir()
            (src / 'root.tex').write_text('hi', encoding='utf-8')

            # dst inside src must not recurse infinitely.
            nested_dst = src / 'out'
            arxiv_tool.prepare_directory(src, nested_dst, force=False)
            self.assertTrue((nested_dst / 'root.tex').is_file())
            self.assertFalse((nested_dst / 'out').exists())

            # dst == src or dst parent of src must raise ValueError.
            with self.assertRaises(ValueError):
                arxiv_tool.prepare_directory(src, src, force=True)
            with self.assertRaises(ValueError):
                arxiv_tool.prepare_directory(src, base, force=True)

    def test_rm_dirs_and_remove_useless_files_safe_on_symlinks_and_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            (d / 'empty' / 'nested').mkdir(parents=True)
            (d / 'styles').mkdir()
            (d / 'styles' / 'my.sty').write_text('% sty', encoding='utf-8')
            (d / 'build.out').mkdir()  # directory matching '*.out' glob!
            (d / 'data.xml').write_text('<ok/>', encoding='utf-8')
            (d / 'root.run.xml').write_text('<biblatex/>', encoding='utf-8')
            (d / 'link_to_styles').symlink_to(d / 'styles')

            arxiv_tool.remove_useless_files(d, root_stem='root')
            self.assertTrue((d / 'build.out').is_dir())
            self.assertTrue((d / 'data.xml').is_file())
            self.assertFalse((d / 'root.run.xml').exists())

            arxiv_tool.rm_dirs(d)
            self.assertFalse((d / 'empty').exists())
            self.assertTrue((d / 'styles' / 'my.sty').is_file())
            self.assertTrue((d / 'link_to_styles').is_symlink())


class TestCompileAndIntegration(unittest.TestCase):
    def test_compile_and_collect_checks_exit_codes_and_detects_bibtex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            root = d / 'paper.tex'
            root.write_text('\\documentclass{article}\\begin{document}Hi\\end{document}', encoding='utf-8')
            (d / 'paper.aux').write_text('\\bibdata{refs}\n', encoding='utf-8')

            calls = []

            def _fake_run(cmd, cwd, check):
                calls.append((cmd, cwd, check))
                if cmd[0] == 'arxiv-collector':
                    (pathlib.Path(cwd) / 'arxiv.tar.gz').write_bytes(b'TARBALL')
                return subprocess.CompletedProcess(cmd, 0)

            with mock.patch('shutil.which', return_value='/usr/bin/tool'), \
                 mock.patch('subprocess.run', side_effect=_fake_run):
                out = arxiv_tool.compile_and_collect(d, root, 'out.tar.gz', bib_tool='auto')

            self.assertEqual(out, d / 'out.tar.gz')
            self.assertEqual(out.read_bytes(), b'TARBALL')
            cmds = [c[0] for c in calls]
            self.assertEqual(
                cmds,
                [
                    ['pdflatex', '-interaction=nonstopmode', 'paper.tex'],
                    ['bibtex', 'paper'],
                    ['pdflatex', '-interaction=nonstopmode', 'paper.tex'],
                    ['pdflatex', '-interaction=nonstopmode', 'paper.tex'],
                    ['arxiv-collector', 'paper.tex'],
                ],
            )

    @unittest.skipUnless(shutil.which('pdflatex'), 'pdflatex not installed')
    def test_end_to_end_nested_paper_compiles_with_pdflatex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            src = base / 'my paper src'  # includes spaces!
            dst = base / 'my paper out'
            (src / 'sections' / 'nested').mkdir(parents=True)
            (src / 'figs' / 'a').mkdir(parents=True)
            (src / 'figs' / 'b').mkdir(parents=True)
            (src / 'styles').mkdir(parents=True)

            (src / 'styles' / 'custom.sty').write_text(
                '\\ProvidesPackage{styles/custom}\n\\newcommand{\\mytag}{CUSTOM-OK}\n',
                encoding='utf-8',
            )
            _make_minimal_png(src / 'figs' / 'a' / 'my_plot.png')
            _make_minimal_png(src / 'figs' / 'b' / 'my_plot.png')

            (src / 'sections' / 'nested' / 'part.tex').write_text(
                'Nested content with \\mytag.\n'
                '\\includegraphics[width=1cm]{figs/b/my_plot}\n',
                encoding='utf-8',
            )
            (src / 'sections' / '1.intro.tex').write_text(
                'Intro with 50\\% gain % private draft note\n'
                '\\includegraphics{figs/a/my_plot.png}\n'
                '\\includegraphics{figs/a/my_plot.png}\n'
                '\\input{sections/nested/part}\n',
                encoding='utf-8',
            )
            (src / 'main.tex').write_text(
                '\\documentclass{article}\n'
                '\\usepackage{graphicx}\n'
                '\\usepackage{styles/custom}\n'
                '\\begin{document}\n'
                '% \\input{nonexistent_section}\n'
                '\\input{sections/1.intro}\n'
                '\\end{document}\n',
                encoding='utf-8',
            )

            arxiv_tool.main([str(src), str(dst), '--no-compile', '--pdfoutput'])

            out_tex = (dst / 'main.tex').read_text(encoding='utf-8')
            self.assertTrue(out_tex.startswith('\\pdfoutput=1\n'))
            self.assertNotIn('private draft note', out_tex)
            self.assertFalse((dst / 'sections').exists())
            self.assertFalse((dst / 'figs').exists())
            self.assertTrue((dst / 'styles' / 'custom.sty').is_file())

            # Compile with real pdflatex and verify the 4-pass message actually appears in the log!
            proc = subprocess.run(
                ['pdflatex', '-interaction=nonstopmode', 'main.tex'],
                cwd=str(dst),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + '\n' + proc.stderr)
            self.assertTrue((dst / 'main.pdf').is_file())
            log_text = (dst / 'main.log').read_text(encoding='utf-8', errors='replace')
            self.assertIn('get arXiv to do 4 passes: Label(s) may have changed. Rerun', log_text)

    @unittest.skipUnless(
        shutil.which('pdflatex') and shutil.which('bibtex'),
        'pdflatex or bibtex not installed',
    )
    def test_ieee_example_paper_end_to_end(self) -> None:
        ieee_src = pathlib.Path(__file__).resolve().parent.parent / 'examples' / 'ieee_paper'
        self.assertTrue(ieee_src.is_dir(), 'Expected examples/ieee_paper fixture to exist')

        with tempfile.TemporaryDirectory() as tmp:
            dst = pathlib.Path(tmp) / 'ieee_out'
            arxiv_tool.main([
                str(ieee_src),
                str(dst),
                '--no-compile',
                '--pdfoutput',
                '--ignore-img',
                'keep_logo.png',
            ])

            # Emptied folders removed; non-empty asset/ignored folders preserved.
            self.assertFalse((dst / 'sections').exists())
            self.assertFalse((dst / 'macros').exists())
            self.assertFalse((dst / 'figures' / 'exp_a').exists())
            self.assertFalse((dst / 'figures' / 'exp_b').exists())
            self.assertTrue((dst / 'figures' / 'ignored' / 'Keep_Logo.png').is_file())
            self.assertTrue((dst / 'styles' / 'custom_macros.sty').is_file())
            self.assertTrue((dst / 'bib' / 'references.bib').is_file())
            self.assertTrue((dst / 'data' / 'metadata.xml').is_file())

            # Flattened, collision-disambiguated figures exist with distinct bytes.
            self.assertTrue((dst / 'teaserfig.png').is_file())
            self.assertTrue((dst / 'systemarch.png').is_file())
            self.assertTrue((dst / 'expresult.png').is_file())
            self.assertTrue((dst / 'resultsplot.png').is_file())
            self.assertTrue((dst / 'plot.png').is_file())
            self.assertTrue((dst / 'figures-expb-plot.png').is_file())
            self.assertNotEqual(
                (dst / 'plot.png').read_bytes(),
                (dst / 'figures-expb-plot.png').read_bytes(),
            )

            # Comments stripped, verbatim preserved, tight % preserved, subfile preamble dropped.
            root_tex = (dst / 'root.tex').read_text(encoding='utf-8')
            self.assertTrue(root_tex.startswith('\\pdfoutput=1\n'))
            self.assertNotIn('double-check this draft note', root_tex)
            self.assertNotIn('add grant number', root_tex)
            self.assertIn('% verbatim comment kept intact', root_tex)
            self.assertIn('\\verb|% \\input{not_real}|', root_tex)
            self.assertIn('tight%\nly joined', root_tex)
            self.assertNotIn('\\documentclass[../root.tex]{subfiles}', root_tex)

            # Compile with pdflatex -> auto-detected bibtex -> pdflatex x2.
            run = lambda cmd: subprocess.run(
                cmd, cwd=str(dst), capture_output=True, text=True, check=False
            )
            p1 = run(['pdflatex', '-interaction=nonstopmode', 'root.tex'])
            self.assertEqual(p1.returncode, 0, msg=p1.stdout + '\n' + p1.stderr)
            self.assertEqual(arxiv_tool.detect_bib_tool(dst, 'root'), 'bibtex')

            pb = run(['bibtex', 'root'])
            self.assertEqual(pb.returncode, 0, msg=pb.stdout + '\n' + pb.stderr)

            for _ in range(2):
                p = run(['pdflatex', '-interaction=nonstopmode', 'root.tex'])
                self.assertEqual(p.returncode, 0, msg=p.stdout + '\n' + p.stderr)

            self.assertTrue((dst / 'root.pdf').is_file())
            self.assertTrue((dst / 'root.bbl').is_file())
            log_text = (dst / 'root.log').read_text(encoding='utf-8', errors='replace')
            self.assertIn('get arXiv to do 4 passes: Label(s) may have changed. Rerun', log_text)


if __name__ == '__main__':
    unittest.main()
