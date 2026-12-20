# arxiv_tool

Some tools for working with arXiv papers.

## Installation

Install the requirements of
`arxiv-collector`: [arxiv-collector · PyPI](https://pypi.org/project/arxiv-collector/#requirements)

Install `arxiv_tool`:

```bash
pip install arxiv_tool
```

## Usage

1. Copy the sources of the paper in a directory, e.g., `paper_src/`.
2. Run `python -m arxiv_tool paper_src paper_out` to generate the submission archive (`paper_out/paper_out.tar.gz`).
3. Upload the archive to arXiv.

By default, `arxiv_tool` looks for `root.tex`, then `main.tex`, or auto-detects a single `.tex` file containing `\documentclass`. You can also specify it explicitly with `--root <file.tex>`.

Common options:

- `--root, -r <file.tex>`: specify the main `.tex` file (supports nested paths like `src/main.tex`).
- `-f, --force`: delete and recreate `dst_dir` if it already exists.
- `--ignore-img <name ...>`: image filenames or relative paths to leave untouched (case-insensitive).
- `--bib-tool {auto,biber,bibtex,none}`: bibliography backend (`auto` detects `biber`, `bibtex`, or none).
- `--keep-comments`: keep LaTeX comments instead of stripping them.
- `--pdfoutput`: prepend `\pdfoutput=1` so arXiv builds with `pdflatex`.
- `--no-compile`: only clean, fuse, and flatten sources without running `pdflatex` / `arxiv-collector`.
- `-o, --output <name.tar.gz>`: custom output archive filename inside `dst_dir`.

All available options can be found by running `arxiv_tool --help`.

## Development

Install the requirements:

```bash
pip install -r requirements.txt
```

Run tests (includes end-to-end compilation of the sample IEEE paper in `examples/ieee_paper/`):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Try it on the sample IEEE-like paper:

```bash
python3 -m arxiv_tool examples/ieee_paper /tmp/ieee_out --pdfoutput --ignore-img keep_logo.png
```

## Future features

- [ ] Directly clone the sources from GitHub
- [x] Support more cases (nested folders, `\include`, `\subfile`, `\import`/`\subimport`, `\graphicspath`, BibTeX/Biber auto-detection, etc.)

## References

- [How to publish your preprints on Arxiv • Northern Robotics Laboratory](https://norlab.ulaval.ca/research/publish-prepints-arxiv/)
