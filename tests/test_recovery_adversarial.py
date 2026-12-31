"""Independent synthetic regressions for recovery's deterministic output gate.

These fixtures contain no live pages, archive contents, private state or browser
data. They exercise rendering separately from probabilistic source review.
"""
import pytest

from link_processing.archive.inert_syntax import inspect_body
from link_processing.archive.render import render_document, validate_inert_markdown
from link_processing.archive.text_encoding import restore_representation
from link_processing.contracts import PipelineError, canonical_json


def unchecked_document(body):
    return b"---\n" + canonical_json({"kind": "fixture"}) + b"\n---\n\n" + body.encode()


def test_invalid_backtick_info_cannot_hide_active_html_from_terminal_gate():
    # CommonMark disallows backticks anywhere in a backtick opener's info string.
    body = '```not`valid\n<img src="https://example.com/pixel">\n```\n'
    with pytest.raises(PipelineError, match="active-markdown-output"):
        validate_inert_markdown(unchecked_document(body))
    assert inspect_body(body).counts["active-html"] == 1


def test_invalid_opener_literalizes_visible_markup_without_changing_source():
    body = ('```not`valid\n<img src="https://example.com/pixel">\n\n'
            '```text\nThis is a real balanced fence.\n```\n')
    metadata, visible = validate_inert_markdown(render_document({}, body))
    assert "<img" not in visible
    assert not inspect_body(visible).counts
    assert restore_representation(metadata, visible) == ({}, body)


@pytest.mark.parametrize("body", [
    "[Action](javascript\\:example())\n",
    "[Action](java&#x73;cript\\:example())\n",
    "[Action](javascript\\&#58;example())\n",
    "[Action](data\\:text/html,example)\n",
    "[Action](file\\:///example)\n",
    "[Action][ref]\n\n[ref]: javascript\\:example()\n",
])
def test_commonmark_destination_unescaping_cannot_bypass_uri_rejection(body):
    with pytest.raises(PipelineError, match="active-markdown-output"):
        validate_inert_markdown(unchecked_document(body))
    with pytest.raises(PipelineError, match="active-markdown-output"):
        render_document({}, body)


@pytest.mark.parametrize("backslashes", [0, 2, 4, 6])
def test_even_backslash_runs_cannot_hide_relative_markdown_images(backslashes):
    # An even run unescapes to literal backslashes; it does not escape the !.
    body = "\\" * backslashes + "![Local](media/local.png)\n"
    with pytest.raises(PipelineError, match="active-markdown-output"):
        validate_inert_markdown(unchecked_document(body))
    metadata, visible = validate_inert_markdown(render_document({}, body))
    assert not inspect_body(visible).counts
    assert restore_representation(metadata, visible) == ({}, body)


@pytest.mark.parametrize("backslashes", [1, 3, 5])
def test_odd_backslash_runs_keep_inert_literal_relative_image_text(backslashes):
    body = "\\" * backslashes + "![Local](media/local.png)\n"
    metadata, visible = validate_inert_markdown(render_document({}, body))
    assert visible == body
    assert "text_encoding" not in metadata


def test_educational_fenced_escape_examples_remain_literal():
    body = ('```markdown\n[Action](javascript\\:example())\n'
            '\\\\![Local](media/local.png)\n'
            '<img src="https://example.com/pixel">\n```\n')
    metadata, visible = validate_inert_markdown(render_document({}, body))
    assert visible == body
    assert "text_encoding" not in metadata
