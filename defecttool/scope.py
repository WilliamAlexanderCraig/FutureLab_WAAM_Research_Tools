"""Scope: wire-fed processes. Mainly wire-arc (an electric arc melting a wire feedstock), plus wire melted by a
laser or electron beam (WLAM / wire-laser DED, wire EBAM), which is tagged "wire-laser / EB" so the analysis pages
can leave it out (papers.wire_beam, examples.family).

In scope: WAAM / wire-arc DED and the arc processes it is built on: GMAW (MIG/MAG, short-circuit, pulsed),
CMT, plasma arc (PAW) and TIG (GTAW) with wire. Arc-welding studies count too, because their sensing carries
over to WAAM.
Out of scope: powder feedstock (powder bed, LPBF/SLM, blown-powder DED), laser or electron-beam processes that
don't name a wire, friction stir deposition, cold spray, binder jetting, polymer printing.
"""


from __future__ import annotations

import re

WIRE_ARC, WIRE_BEAM_FAMILY = "wire-arc", "wire-beam"
FAMILY_LABEL = "wire-laser / EB"

ARC = re.compile(
    r"wire.{0,3}arc|\bwaam\b|arc.{0,10}additive|arc.based|arc ded|\bded.arc\b|"
    r"gas metal arc|\bgmaw|\bmig\b|\bmag\b|metal inert gas|cold metal transfer|\bcmt\b|"
    r"plasma arc|plasma transferred arc|\bpaw\b|\bpta\b|gas tungsten arc|\bgtaw|\btig\b|tungsten inert gas|"
    r"arc weld|welding arc|electric arc|short.circuit|\barc\b|co2 weld|\ber\s?\d{2,4}", re.I)  # ER70S-6, ER5356 = arc wire
NON_ARC = re.compile(
    r"laser|electron.beam|\bebm\b|powder|\bslm\b|\blpbf\b|\bl-pbf\b|selective laser|powder bed|"
    r"friction stir|\bafsd\b|cold spray|binder jet|polymer|fused (deposition|filament)|\bfdm\b|\bfff\b|"
    r"stereolithograph|inkjet|sintering", re.I)


# Wire feedstock melted by a laser or an electron beam: WLAM, wire-laser DED, wire EBAM. Not powder.
WIRE_BEAM = re.compile(
    r"wire.{0,20}(?:laser|electron.beam)|(?:laser|electron.beam).{0,30}\bwire|\bwlam\b|\bwl.?ded\b|\bwlmd\b|"
    r"\bebam\b|\bebf3\b|electron beam freeform", re.I)


def text_is_wire_beam(text: str) -> bool:
    """A title/abstract/reference about wire-fed laser or electron-beam AM (and not powder-fed)."""
    text = text or ""
    return bool(WIRE_BEAM.search(text)) and not re.search(r"powder", text, re.I)


def process_family(process: str | None) -> str | None:
    """"wire-arc", "wire-beam" (wire melted by a laser or electron beam), "out" (powder, friction stir, ...), or
    None if unknown/unstated."""
    if not process or not process.strip():
        return None
    if ARC.search(process):
        return WIRE_ARC      # hybrids that include an arc (e.g. laser-arc hybrid) count as wire-arc
    if text_is_wire_beam(process):
        return WIRE_BEAM_FAMILY
    if NON_ARC.search(process):
        return "out"
    return None


def process_in_scope(process: str | None) -> bool | None:
    """True for a wire-fed process (wire-arc or wire-laser / EB), False for a clearly out-of-scope one, None if
    unknown/unstated."""
    fam = process_family(process)
    return None if fam is None else fam != "out"


def tag_papers(con, paper_ids=None) -> int:
    """Set papers.wire_beam: 1 if any of its examples is wire-laser / EB, or (no examples) its title is about
    wire-laser / EB and not wire-arc. Returns how many papers are tagged."""
    where = f" WHERE id IN ({','.join('?' * len(paper_ids))})" if paper_ids else ""
    with con:
        for p in con.execute("SELECT id, title FROM papers" + where, list(paper_ids or [])).fetchall():
            fams = {r[0] for r in con.execute("SELECT family FROM examples WHERE paper_id = ?", (p[0],))}
            if fams:
                beam = WIRE_BEAM_FAMILY in fams
            else:
                beam = text_is_wire_beam(p[1] or "") and not ARC.search(p[1] or "")
            con.execute("UPDATE papers SET wire_beam = ? WHERE id = ?", (int(beam), p[0]))
    return con.execute("SELECT count(*) FROM papers WHERE wire_beam = 1").fetchone()[0]


def text_is_wire_arc(text: str) -> tuple[bool, bool]:
    """For a title/abstract/reference: (mentions a wire-arc process, mentions a non-arc AM process).
    Plain "welding" (or "wire-based DED") counts as arc unless a laser, powder, friction-stir or similar process is mentioned."""
    text = text or ""
    non_arc = bool(NON_ARC.search(text))
    # "wire-based DED" with no laser or electron beam named is, in practice, wire-arc DED
    arc = bool(ARC.search(text)) or (bool(re.search(r"weld|wire.{0,10}(directed energy deposition|\bded\b)", text, re.I))
                                     and not non_arc)
    return arc, non_arc
