"""Integration tests that build real Sphinx projects using the domain."""

from __future__ import annotations

import re
from html import unescape
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from io import StringIO

    from sphinx.application import Sphinx


def _text(html: str) -> str:
    """Collapse an HTML fragment to its visible text."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html)).strip()


def _signatures(html: str) -> dict[str, str]:
    """Map each ``desc_signature`` id to its rendered text."""
    out: dict[str, str] = {}
    for match in re.finditer(r'<dt class="sig[^"]*"[^>]*id="([^"]*)"[^>]*>(.*?)</dt>', html, re.S):
        out[match.group(1)] = _text(match.group(2)).rstrip("¶").strip()
    return out


def _group_titles(html: str) -> list[str]:
    """Return the rendered title of every ``sv:group`` on the page, in order."""
    return [
        unescape(_text(m.group(1)))
        for m in re.finditer(r'<dt class="[^"]*sv-group-title[^"]*">(.*?)</dt>', html, re.S)
    ]


def _sig_links(html: str, sig_id: str) -> dict[str, str]:
    """Map link text to href for the internal references inside one signature."""
    match = re.search(rf'<dt class="sig[^"]*"[^>]*id="{sig_id}"[^>]*>(.*?)</dt>', html, re.S)
    if match is None:
        return {}
    return {
        _text(m.group(2)): m.group(1)
        for m in re.finditer(
            r'<a class="reference internal" href="([^"]*)"[^>]*>(.*?)</a>', match.group(1), re.S
        )
    }


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_build_succeeds_without_warnings(app: Sphinx, warning: StringIO) -> None:
    app.build()
    assert warning.getvalue() == ""


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_objects_registered(app: Sphinx) -> None:
    app.build()
    objects = app.env.get_domain("sv").objects  # type: ignore[attr-defined]
    assert objects["fifo"].objtype == "module"
    assert objects["my_pkg::clog2"].objtype == "function"
    assert objects["counter"].objtype == "module"
    assert objects["counter_pkg::sat_add"].objtype == "function"
    assert objects["counter_pkg::state_t"].objtype == "typedef"
    # Namespaced objects use their fully qualified names.
    assert objects["chip_top::alu"].objtype == "module"
    assert objects["chip_top::sub::reset"].objtype == "task"


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_manual_signature_rendering(app: Sphinx) -> None:
    app.build()
    sigs = _signatures((app.outdir / "index.html").read_text())
    assert (
        sigs["module-fifo"] == "module fifo #(int DEPTH = 16)(input logic clk, output logic full)"
    )
    # A member nested in a package drops the redundant enclosing-scope prefix.
    assert sigs["function-my_pkg-clog2"].startswith("function clog2(int value)")
    assert "int" in sigs["function-my_pkg-clog2"]


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autodoc_module_expands_ports_and_params(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    sigs = _signatures(html)
    assert sigs["module-counter"] == "module counter"
    # Members show their direction and drop the redundant ``counter::`` prefix.
    assert sigs["parameter-counter-WIDTH"] == "parameter WIDTH: int = 8"
    assert sigs["port-counter-clk"] == "input clk: logic"
    assert sigs["port-counter-count"] == "output count: logic [WIDTH-1:0]"
    # Parameters and ports are grouped under rubric headings...
    assert '<p class="rubric">Parameters</p>' in html
    assert '<p class="rubric">Ports</p>' in html
    # ...and each signal's trailing comment becomes its description.
    assert "The counter clock." in _text(html)
    assert "Counter width in bits." in _text(html)


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autodoc_groups_ports_and_params(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    sigs = _signatures(html)
    # Ungrouped ports still render (before any group), and grouped members keep
    # their own signatures and ids.
    assert sigs["port-router-clk"] == "input clk: logic"
    assert sigs["port-router-in_data"] == "input in_data: logic [WIDTH-1:0]"
    assert sigs["parameter-router-WIDTH"] == "parameter WIDTH: int = 32"
    # The parameter banner and the port @group / banner become group headings...
    assert set(_group_titles(html)) >= {"Sizing", "Ingress", "Egress"}
    # ...inside the existing section rubrics, which are unchanged.
    assert '<p class="rubric">Parameters</p>' in html
    assert '<p class="rubric">Ports</p>' in html
    # A group's continuation-comment description renders under its heading.
    assert "The inbound payload channel." in _text(html)


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_group_stylesheet_is_bundled_and_linked(app: Sphinx) -> None:
    app.build()
    css = app.outdir / "_static" / "sv-domain.css"
    assert css.exists()
    assert "sv-group-title" in css.read_text()
    assert "sv-domain.css" in (app.outdir / "index.html").read_text()


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_group_renders_as_nested_definition_list(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    # Each group is a definition list wrapping its members in the definition body.
    assert '<dl class="sv-group' in html
    # The ungrouped port renders before the first group; a grouped port renders
    # after its group title -> the section reads Ports > ungrouped > group > member.
    pos_clk = html.index('id="port-router-clk"')
    pos_group = re.search(r'<dt class="[^"]*sv-group-title[^"]*">\s*Ingress', html)
    pos_in_data = html.index('id="port-router-in_data"')
    assert pos_group is not None
    assert pos_clk < pos_group.start() < pos_in_data


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_manual_group_directive(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    sigs = _signatures(html)
    # A hand-written sv:group renders its title and holds its nested ports, which
    # register under the enclosing module's namespace.
    assert {"Clock & Reset", "Pads"} <= set(_group_titles(html))
    assert sigs["port-gpio-clk"] == "input clk: logic"
    assert sigs["port-gpio-pins"] == "output pins: logic [7:0]"
    assert "The single synchronous clock domain." in _text(html)


@pytest.mark.sphinx(
    "html",
    testroot="sv-basic",
    freshenv=True,
    confoverrides={"sv_autodoc_group_banners": False},
)
def test_group_banners_config_disables_banner_markers(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    titles = _group_titles(html)
    # Banner-declared groups disappear; the @group tag and the manual sv:group
    # directive are unaffected.
    assert "Sizing" not in titles
    assert "Egress" not in titles
    assert "Ingress" in titles
    assert {"Clock & Reset", "Pads"} <= set(titles)


@pytest.mark.sphinx(
    "html",
    testroot="sv-basic",
    freshenv=True,
    confoverrides={"sv_qualify_nested_names": True},
)
def test_qualify_nested_names_restores_scope_prefix(app: Sphinx) -> None:
    app.build()
    sigs = _signatures((app.outdir / "index.html").read_text())
    assert sigs["parameter-counter-WIDTH"] == "parameter counter::WIDTH: int = 8"
    assert sigs["port-counter-clk"] == "input counter::clk: logic"


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autodoc_package_recurses_into_members(app: Sphinx) -> None:
    app.build()
    sigs = _signatures((app.outdir / "index.html").read_text())
    assert "package-counter_pkg" in sigs
    assert sigs["enumerator-counter_pkg-IDLE"] == "IDLE"
    assert sigs["function-counter_pkg-sat_add"].startswith("function sat_add")


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autoclass_renders_data_members(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    sigs = _signatures(html)
    text = _text(html)
    assert sigs["class-txn_item"] == "class txn_item"
    # Data members render under a Properties rubric with type, name and doc.
    assert '<p class="rubric">Properties</p>' in html
    assert "int unsigned burst_len" in text
    assert "Number of beats in the burst." in text
    assert "bit [7:0] tag" in text
    assert "Internal routing tag." in text
    # Methods declared in the class still render alongside the properties.
    assert sigs["function-txn_item-convert2string"].startswith("function convert2string")


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_cross_references_resolve(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    hrefs = {
        _text(m.group(2)): m.group(1)
        for m in re.finditer(
            r'<a class="reference internal" href="([^"]*)"[^>]*>(.*?)</a>', html, re.S
        )
    }
    assert hrefs.get("fifo") == "#module-fifo"
    assert hrefs.get("my_pkg::clog2") == "#function-my_pkg-clog2"
    # The generic :sv:obj: role resolves by unique suffix match.
    assert hrefs.get("color_t") == "#typedef-my_pkg-color_t"
    # Namespaced references resolve to the fully qualified target.
    assert hrefs.get("chip_top::alu") == "#module-chip_top-alu"
    assert hrefs.get("chip_top::sub::reset") == "#task-chip_top-sub-reset"
    # A namespace-relative reference resolves against the enclosing scope.
    assert hrefs.get("reset") == "#task-chip_top-sub-reset"
    # A leading '~' shows only the final component but still resolves.
    assert hrefs.get("alu") == "#module-chip_top-alu"
    # The generic :any: role dispatches through resolve_any_xref.
    assert "fifo" in hrefs


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_signature_type_links(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    # A user-defined type in a module header auto-links to its definition, while
    # built-in types (``logic``) and port names stay plain text.
    assert _sig_links(html, "module-sampler") == {
        "my_pkg::color_t": "#typedef-my_pkg-color_t",
    }
    # An explicit :sv:type: role written inside the signature links the same way.
    assert _sig_links(html, "module-bridge") == {
        "my_pkg::color_t": "#typedef-my_pkg-color_t",
    }
    # The linked type does not change the visible signature text.
    sigs = _signatures(html)
    assert sigs["module-sampler"] == (
        "module sampler #(int N = 4)(input my_pkg::color_t tint, output logic done)"
    )


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_object_index_generated(app: Sphinx) -> None:
    app.build()
    index_html = (app.outdir / "sv-objindex.html").read_text()
    assert "SystemVerilog Object Index" in index_html
    assert "fifo" in _text(index_html)


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autointerface_renders_signals_and_modports(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    sigs = _signatures(html)
    text = _text(html)
    # The interface itself is registered and its signature renders.
    assert "interface-axi_if" in sigs
    assert sigs["interface-axi_if"] == "interface axi_if"
    # Body signals appear under a Signals rubric.
    assert '<p class="rubric">Signals</p>' in html
    assert "logic [W-1:0] data" in text
    assert "Data bus width" in text  # leading doc comment from axi_if.sv
    # Modports are documented with their direction list in the signature.
    assert "modport-axi_if-master" in sigs
    assert "output data" in sigs["modport-axi_if-master"]
    assert "modport-axi_if-slave" in sigs
    assert "input data" in sigs["modport-axi_if-slave"]
    # Modport doc comments are preserved.
    assert "Master modport for initiating transfers." in text


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_manual_modport_directive_and_role(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    sigs = _signatures(html)
    # A hand-written sv:modport registers the modport under the enclosing interface.
    assert "modport-bus_if-host" in sigs
    assert sigs["modport-bus_if-host"] == "modport host(output req, input ack)"
    # The sv:modport role creates a working internal link.
    hrefs = {
        _text(m.group(2)): m.group(1)
        for m in re.finditer(
            r'<a class="reference internal" href="([^"]*)"[^>]*>(.*?)</a>', html, re.S
        )
    }
    assert hrefs.get("bus_if::host") == "#modport-bus_if-host"


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autointerface_modports_registered_in_domain(app: Sphinx) -> None:
    app.build()
    objects = app.env.get_domain("sv").objects  # type: ignore[attr-defined]
    assert objects["axi_if"].objtype == "interface"
    assert objects["axi_if::master"].objtype == "modport"
    assert objects["axi_if::slave"].objtype == "modport"


@pytest.mark.sphinx("html", testroot="sv-warnings", freshenv=True)
def test_warning_cases(app: Sphinx, warning: StringIO) -> None:
    app.build()
    warnings = warning.getvalue()
    assert "duplicate SystemVerilog module description of dup_mod" in warnings
    assert "does_not_exist" in warnings
    assert "could not find SystemVerilog module 'nonexistent_module'" in warnings


@pytest.mark.sphinx(
    "html",
    testroot="sv-warnings",
    freshenv=True,
    confoverrides={"sv_autodoc_source_path": ["rtl/a.sv", "rtl"]},
)
def test_autodoc_duplicate_sources(app: Sphinx, warning: StringIO) -> None:
    app.build()
    warnings = warning.getvalue()
    assert "multiple sources for SystemVerilog module 'variant'" in warnings
    assert "rtl/a.sv, rtl/b.sv; using rtl/a.sv" in warnings
    assert "pinned" not in warnings

    sigs = _signatures((app.outdir / "index.html").read_text())
    assert "port-variant-from_a" in sigs
    assert "port-variant-from_b" not in sigs
    assert "port-pinned-from_b" in sigs
    assert "port-pinned-from_a" not in sigs


@pytest.mark.sphinx("html", testroot="sv-noindex", freshenv=True)
def test_autodoc_no_index_skips_members(app: Sphinx, warning: StringIO) -> None:
    app.build()
    # The same objects render on two pages: no duplicate-object warnings.
    assert "duplicate" not in warning.getvalue()
    # Only the detail page registers targets, members included.
    objects = app.env.get_domain("sv").objects  # type: ignore[attr-defined]
    assert {"counter", "counter::clk", "counter::WIDTH", "counter_pkg::IDLE"} <= set(objects)
    assert all(entry.docname == "detail" for entry in objects.values())
    # The summary page still renders the members, just without ids.
    summary = (app.outdir / "summary.html").read_text()
    assert "Counter width in bits." in summary
    assert "port-counter-clk" not in summary
    assert "enumerator-counter_pkg-IDLE" not in summary


@pytest.mark.sphinx("html", testroot="sv-preproc", freshenv=True)
def test_autodoc_preprocessor_options(app: Sphinx, warning: StringIO) -> None:
    app.build()
    page = (app.outdir / "index.html").read_text()
    # The define-gated module resolves, and its include-supplied macro expands.
    assert "gated_mod" in page
    text = _text(page)
    assert "[12-1:0]" in text
    assert "= 16" in text
    # A module gated behind an undefined macro stays invisible.
    assert "could not find SystemVerilog module 'hidden_mod'" in warning.getvalue()
    assert "could not find SystemVerilog module 'gated_mod'" not in warning.getvalue()


@pytest.mark.sphinx("html", testroot="sv-diagnostics", freshenv=True)
def test_autodoc_warns_on_parse_errors(app: Sphinx, warning: StringIO) -> None:
    app.build()
    out = warning.getvalue()
    # Located at the SystemVerilog source line, and reported once per file even
    # though two directives resolve against it.
    assert "broken.sv:3" in out
    assert "SystemVerilog parse diagnostic" in out
    assert out.count("broken.sv:3") == 1


@pytest.mark.sphinx(
    "html",
    testroot="sv-diagnostics",
    freshenv=True,
    confoverrides={"sv_autodoc_warn_on_parse_errors": False},
)
def test_autodoc_parse_errors_silent_by_default(app: Sphinx, warning: StringIO) -> None:
    app.build()
    assert "parse diagnostic" not in warning.getvalue()


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_class_parameters_and_method_qualifiers_render(app: Sphinx) -> None:
    app.build()
    sigs = _signatures((app.outdir / "index.html").read_text())
    assert sigs["class-seq"] == "class seq extends base"
    # Class parameters render as sub-objects, like module parameters.
    assert sigs["parameter-seq-REQ"] == "parameter REQ: type = int"
    assert sigs["parameter-seq-N"] == "parameter N: int = 4"
    assert sigs["task-seq-run"].startswith("protected virtual task run")
    assert sigs["function-seq-count"].startswith("static function count")


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_manual_class_signature_renders_parameters(app: Sphinx) -> None:
    app.build()
    sigs = _signatures((app.outdir / "index.html").read_text())
    assert sigs["class-pclass"].startswith("class pclass #(type T = int, int N = 4)")


@pytest.mark.sphinx("html", testroot="sv-strict", freshenv=True)
def test_xref_warnings_silent_by_default(app: Sphinx, warning: StringIO) -> None:
    app.build()
    out = warning.getvalue()
    assert "no_such_module" not in out
    assert "ambiguous" not in out
    assert "missing_t" not in out


@pytest.mark.sphinx(
    "html",
    testroot="sv-strict",
    freshenv=True,
    confoverrides={"sv_warn_unresolved_xrefs": True},
)
def test_strict_xrefs_warn_on_unresolved_and_ambiguous(app: Sphinx, warning: StringIO) -> None:
    app.build()
    out = warning.getvalue()
    assert "no_such_module" in out
    assert "missing_t" in out
    assert "ambiguous SystemVerilog reference 'word_t'" in out
    assert "pkg_a::word_t, pkg_b::word_t" in out


@pytest.mark.sphinx(
    "html",
    testroot="sv-strict",
    freshenv=True,
    confoverrides={"nitpicky": True},
)
def test_nitpicky_warns_on_ambiguous_match(app: Sphinx, warning: StringIO) -> None:
    app.build()
    assert "pkg_a::word_t, pkg_b::word_t" in warning.getvalue()


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_standalone_struct_and_enum_render_members(app: Sphinx, warning: StringIO) -> None:
    app.build()
    sigs = _signatures((app.outdir / "index.html").read_text(encoding="utf-8"))
    assert sigs["struct-beat_s"] == "struct beat_s {logic [7:0] data; logic valid;}"
    assert sigs["enum-power_e"] == "enum power_e {OFF, ON = 2}"
    assert warning.getvalue() == ""


@pytest.mark.sphinx("html", testroot="sv-basic", freshenv=True)
def test_autocovergroup_renders_coverpoints(app: Sphinx) -> None:
    app.build()
    html = (app.outdir / "index.html").read_text()
    text = _text(html)
    assert "covergroup-cov_mod-addr_cg" in _signatures(html)
    assert '<p class="rubric">Coverpoints</p>' in html
    assert "coverpoint cp_addr" in text
    assert "Which address was hit." in text
    assert "cross x_addr" in text
