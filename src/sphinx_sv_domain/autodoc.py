# sphinx-sv-domain: A SystemVerilog language domain for the Sphinx documentation tooling.
# Copyright (C) 2026 RISCY-Lib Contributors
#
# This library is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public
# License along with this library; If not, see <https://www.gnu.org/licenses/>.

"""Autodoc-style directives that document SystemVerilog straight from source.

Each ``sv:auto*`` directive parses a ``.sv``/``.svh`` file with pyslang, finds
the requested declaration, and synthesises the equivalent manual directive
(plus any reST written in the declaration's doc-comment).  Routing autodoc
through the same manual directives means the two paths always render, index and
cross-reference identically.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, ClassVar

from docutils import nodes
from docutils.parsers.rst import directives
from sphinx.util import logging
from sphinx.util.docutils import SphinxDirective

from sphinx_sv_domain.parser import ParseResult, SVDecl, SVGroup, parse_file

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from docutils.nodes import Node
    from sphinx.util.typing import OptionSpec

logger = logging.getLogger(__name__)

__all__ = ["AUTODOC_DIRECTIVES", "SVAutoObject"]

#: Object kinds that ``sv:auto*`` directives can document.
_AUTO_KINDS = (
    "module",
    "interface",
    "program",
    "package",
    "class",
    "function",
    "task",
    "typedef",
    "covergroup",
)

_SV_SUFFIXES = (".sv", ".svh")
_INDENT = "   "

# Per-process parse cache keyed by (path, mtime, group_banners); pyslang parsing
# is pure so this is safe under Sphinx's process-based parallel builds.
_PARSE_CACHE: dict[
    tuple[str, float, bool, tuple[str, ...], tuple[str, ...], str | None], ParseResult
] = {}

# Files whose diagnostics were already reported in this build, so that every
# ``sv:auto*`` directive naming the same file warns only once.  Cleared by
# :func:`reset_reported_diagnostics` when a build starts.
_REPORTED: set[str] = set()


def reset_reported_diagnostics(*_args: object) -> None:
    """Forget which files already had their diagnostics reported."""
    _REPORTED.clear()


class SVAutoObject(SphinxDirective):
    """Document a SystemVerilog declaration parsed from a source file."""

    required_arguments = 1
    optional_arguments = 0
    final_argument_whitespace = True
    has_content = True
    option_spec: ClassVar[OptionSpec] = {
        "file": directives.unchanged,
        "no-index": directives.flag,
        "no-index-entry": directives.flag,
        "members": directives.flag,
        "no-members": directives.flag,
        "no-functions": directives.flag,
    }

    def run(self) -> list[Node]:
        base_kind = self.name.split(":")[-1].removeprefix("auto")
        name = self.arguments[0].strip()

        result = self._resolve(name, base_kind)
        if result is None:
            return [self._warn(f"could not find SystemVerilog {base_kind} '{name}'")]
        path, decl, all_decls = result
        self.env.note_dependency(path)

        by_parent = _group_by_parent(all_decls)
        rst = "\n".join(self._render(decl, by_parent, indent=0))
        parsed = self.parse_text_to_nodes(rst, offset=self.content_offset)

        # Append any hand-written directive content after the generated body.
        if self.content:
            parsed += self.parse_content_to_nodes()
        return parsed

    # -- source resolution --------------------------------------------------
    def _resolve(
        self,
        name: str,
        kind: str,
    ) -> tuple[str, SVDecl, list[SVDecl]] | None:
        first = None
        matches: list[str] = []
        # Overlapping source roots can enumerate the same file more than once.
        for path in dict.fromkeys(os.path.normpath(p) for p in self._candidate_files()):
            parsed = self._parse(path)
            if first is None:
                self._report_diagnostics(path, parsed)
            for decl in parsed.declarations:
                if decl.kind == kind and decl.name == name:
                    if first is None:
                        first = path, decl, parsed.declarations
                    else:
                        self.env.note_dependency(path)
                    matches.append(path)
                    break

        if len(matches) > 1:
            sources = [self._source_label(path) for path in matches]
            logger.warning(
                "multiple sources for SystemVerilog %s '%s': %s; using %s. "
                "Use :file: to select a source explicitly.",
                kind,
                name,
                ", ".join(sources),
                sources[0],
                location=(self.env.docname, self.lineno),
                type="sv",
                subtype="ambiguous-source",
            )
        return first

    def _source_label(self, path: str) -> str:
        try:
            return os.path.relpath(path, self.env.srcdir).replace(os.sep, "/")
        except ValueError:  # Source on another Windows drive.
            return path

    def _parse(self, path: str) -> ParseResult:
        cfg = self.config
        include_dirs = tuple(
            d if os.path.isabs(d) else os.path.join(self.env.srcdir, d)
            for d in _as_list(cfg.sv_autodoc_include_dirs)
        )
        return _parse_cached(
            path,
            cfg.sv_autodoc_group_banners,
            include_dirs,
            tuple(_as_list(cfg.sv_autodoc_defines)),
            cfg.sv_autodoc_std,
        )

    def _report_diagnostics(self, path: str, parsed: ParseResult) -> None:
        """Warn once per build and file about pyslang diagnostics, if enabled."""
        if not self.config.sv_autodoc_warn_on_parse_errors or not parsed.diagnostics:
            return
        if path in _REPORTED:
            return
        _REPORTED.add(path)
        for diag in parsed.diagnostics:
            where = diag.file if diag.file and os.path.isabs(diag.file) else path
            location = f"{where}:{diag.line}" if diag.line else where
            logger.warning(
                "SystemVerilog parse diagnostic: %s [%s]",
                diag.message,
                diag.code,
                location=location,
                type="sv",
                subtype="parse",
            )

    def _candidate_files(self) -> list[str]:
        explicit = self.options.get("file")
        if explicit:
            return [self.env.relfn2path(explicit)[1]]

        configured = self.config.sv_autodoc_source_path
        if not configured:
            return []
        roots = [configured] if isinstance(configured, str) else list(configured)

        files: list[str] = []
        for root in roots:
            abs_root = root if os.path.isabs(root) else os.path.join(self.env.srcdir, root)
            if os.path.isfile(abs_root):
                files.append(abs_root)
            elif os.path.isdir(abs_root):
                for dirpath, _dirs, filenames in os.walk(abs_root):
                    files.extend(
                        os.path.join(dirpath, fn)
                        for fn in sorted(filenames)
                        if fn.endswith(_SV_SUFFIXES)
                    )
        return files

    # -- reST synthesis -----------------------------------------------------
    @property
    def _no_index(self) -> bool:
        """Whether synthesized objects, members included, skip registration."""
        return "no-index" in self.options

    def _render(
        self,
        decl: SVDecl,
        by_parent: dict[str, list[SVDecl]],
        indent: int,
    ) -> list[str]:
        pad = _INDENT * indent
        body = _INDENT * (indent + 1)
        lines = [f"{pad}.. sv:{decl.kind}:: {_signature_for(decl)}"]

        if decl.kind == "class" and decl.base:
            lines.append(f"{body}:extends: {decl.base}")
        if decl.qualifiers:
            lines.append(f"{body}:qualifiers: {' '.join(decl.qualifiers)}")
        if self._no_index:
            lines.append(f"{body}:no-index:")
        lines.append("")

        for doc_line in decl.doc.splitlines():
            lines.append(body + doc_line if doc_line else "")
        if decl.doc:
            lines.append("")

        want_members = "no-members" not in self.options
        if want_members:
            lines.extend(self._render_members(decl, by_parent, indent + 1))
        return lines

    def _render_members(
        self,
        decl: SVDecl,
        by_parent: dict[str, list[SVDecl]],
        indent: int,
    ) -> list[str]:
        pad = _INDENT * indent
        lines: list[str] = []

        if decl.params:
            lines += [f"{pad}.. rubric:: Parameters", ""]
            lines += _group_section_lines(
                pad,
                "parameter",
                decl.params,
                decl.param_groups,
                _param_signature,
                no_index=self._no_index,
            )
        if decl.ports and decl.kind != "modport":
            lines += [f"{pad}.. rubric:: Ports", ""]
            lines += _group_section_lines(
                pad,
                "port",
                decl.ports,
                decl.port_groups,
                _port_signature,
                no_index=self._no_index,
            )
        for enum in decl.enumerators:
            sig = enum.name if enum.value is None else f"{enum.name} = {enum.value}"
            lines += _member_lines(pad, "enumerator", sig, enum.doc, no_index=self._no_index)
        if decl.members:
            if decl.kind == "class":
                lines += [f"{pad}.. rubric:: Properties", ""]
            elif decl.kind == "interface":
                lines += [f"{pad}.. rubric:: Signals", ""]
            elif decl.kind == "covergroup":
                lines += [f"{pad}.. rubric:: Coverpoints", ""]
            for member in decl.members:
                signature = f"{member.type} {member.name}".strip()
                lines.append(f"{pad}* ``{signature}``")
                doc = getattr(member, "doc", "")
                if doc:
                    lines.append("")
                    body = pad + "  "
                    lines += [body + line if line else "" for line in doc.splitlines()]
                    lines.append("")
            lines.append("")

        skip_kinds = {"function", "task"} if "no-functions" in self.options else set()
        for child in by_parent.get(decl.name, []):
            if child.kind not in skip_kinds:
                lines.extend(self._render(child, by_parent, indent))
        return lines

    # -- helpers ------------------------------------------------------------
    def _warn(self, message: str) -> nodes.system_message:
        logger.warning(message, location=(self.env.docname, self.lineno), type="sv")
        return self.state.document.reporter.warning(message, line=self.lineno)


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------
def _as_list(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    if not value:
        return []
    return [value] if isinstance(value, str) else list(value)


def _parse_cached(
    path: str,
    group_banners: bool,
    include_dirs: tuple[str, ...] = (),
    defines: tuple[str, ...] = (),
    std: str | None = None,
) -> ParseResult:
    def parse() -> ParseResult:
        return parse_file(
            path,
            group_banners=group_banners,
            include_dirs=include_dirs,
            defines=defines,
            std=std,
        )

    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return parse()
    key = (path, mtime, group_banners, include_dirs, defines, std)
    cached = _PARSE_CACHE.get(key)
    if cached is None:
        cached = parse()
        _PARSE_CACHE[key] = cached
    return cached


def _group_by_parent(decls: list[SVDecl]) -> dict[str, list[SVDecl]]:
    grouped: dict[str, list[SVDecl]] = {}
    for decl in decls:
        if decl.parent:
            grouped.setdefault(decl.parent, []).append(decl)
    return grouped


def _member_lines(
    pad: str,
    kind: str,
    signature: str,
    doc: str,
    *,
    no_index: bool = False,
    local: bool = False,
) -> list[str]:
    """Emit an ``sv:<kind>`` directive for a member, with its doc as content."""
    lines = [f"{pad}.. sv:{kind}:: {signature}"]
    if no_index:
        lines.append(f"{pad}{_INDENT}:no-index:")
    if local:
        lines.append(f"{pad}{_INDENT}:localparam:")
    lines.append("")
    if doc:
        body = pad + _INDENT
        lines += [body + line if line else "" for line in doc.splitlines()]
        lines.append("")
    return lines


def _group_section_lines(
    pad: str,
    kind: str,
    members: Sequence[object],
    groups: list[SVGroup],
    signature: Callable[[object], str],
    *,
    no_index: bool = False,
) -> list[str]:
    """Emit the members of one section, ungrouped first then per ``sv:group``.

    Members carry the ``title`` of the group they belong to; because markers are
    sticky, members of a group are contiguous, so the ordered *groups* are filled
    by walking the member list once.
    """
    lines: list[str] = []
    i, n = 0, len(members)

    def _emit(at: str, member: object) -> None:
        lines.extend(
            _member_lines(
                at,
                kind,
                signature(member),
                getattr(member, "doc", ""),
                no_index=no_index,
                local=getattr(member, "is_local", False),
            )
        )

    while i < n and getattr(members[i], "group", None) is None:
        _emit(pad, members[i])
        i += 1

    body = pad + _INDENT
    for group in groups:
        lines += [f"{pad}.. sv:group:: {group.title}", ""]
        if group.desc:
            lines += [body + line if line else "" for line in group.desc.splitlines()]
            lines.append("")
        while i < n and getattr(members[i], "group", None) == group.title:
            _emit(body, members[i])
            i += 1

    # Defensive: emit any members left unclaimed (e.g. an unregistered group).
    while i < n:
        _emit(pad, members[i])
        i += 1
    return lines


def _signature_for(decl: SVDecl) -> str:
    if decl.kind in ("function", "task"):
        args = ", ".join(_arg_text(a) for a in decl.args)
        prefix = f"{decl.return_type} " if decl.kind == "function" and decl.return_type else ""
        return f"{prefix}{decl.name}({args})"
    if decl.kind == "modport" and decl.ports:
        ports_str = ", ".join(f"{p.direction} {p.name}".strip() for p in decl.ports)
        return f"{decl.name} ({ports_str})"
    return decl.name


def _arg_text(arg: object) -> str:
    parts = [
        p
        for p in (getattr(arg, "direction", ""), getattr(arg, "type", ""), getattr(arg, "name", ""))
        if p
    ]
    return " ".join(parts)


def _param_signature(param: object) -> str:
    text = getattr(param, "name", "")
    ptype = getattr(param, "type", "")
    if ptype:
        text = f"{ptype} {text}"
    default = getattr(param, "default", None)
    if default is not None:
        text = f"{text} = {default}"
    return text


def _port_signature(port: object) -> str:
    parts = [
        p
        for p in (
            getattr(port, "direction", ""),
            getattr(port, "type", ""),
            getattr(port, "name", ""),
        )
        if p
    ]
    return " ".join(parts)


#: Mapping of ``auto<kind>`` directive names to the single autodoc directive.
AUTODOC_DIRECTIVES: dict[str, type[SVAutoObject]] = {
    f"auto{kind}": SVAutoObject for kind in _AUTO_KINDS
}
