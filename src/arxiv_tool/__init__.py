"""Prepare your arXiv submissions"""

from .arxiv_tool import (
    ARXIV_FOUR_PASS_MESSAGE,
    IMAGE_EXTENSIONS,
    add_arxiv_message,
    add_pdfoutput,
    compile_and_collect,
    detect_bib_tool,
    extract_graphicspaths,
    find_root_tex,
    fuse_texs,
    main,
    move_figures,
    prepare_directory,
    remove_commented_lines,
    remove_useless_files,
    replace_between_indices,
    rm_dirs,
)

__version__ = "0.0.1"

__all__ = [
    "__version__",
    "ARXIV_FOUR_PASS_MESSAGE",
    "IMAGE_EXTENSIONS",
    "add_arxiv_message",
    "add_pdfoutput",
    "compile_and_collect",
    "detect_bib_tool",
    "extract_graphicspaths",
    "find_root_tex",
    "fuse_texs",
    "main",
    "move_figures",
    "prepare_directory",
    "remove_commented_lines",
    "remove_useless_files",
    "replace_between_indices",
    "rm_dirs",
]
