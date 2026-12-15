# Extraction instructions

You are reading one WAAM (wire arc additive manufacturing) research paper, supplied as page-numbered text
(`=== PAGE n ===` markers; page numbers are the PDF's own page order, starting at 1).
Produce **one JSON object** in the format below describing every defect the paper's *own experiments* observed,
and how each was caused, detected and mitigated. Output JSON only.

## Scope: wire-arc processes only

This database only covers processes where an electric arc melts a wire: WAAM / wire-arc DED, GMAW (MIG/MAG,
short-circuit, pulsed, CO2), CMT, plasma arc (PAW) and TIG (GTAW) with wire, including arc-welding studies.
- If the paper's own experiments use a different process (laser or electron-beam processes, powder feedstock such
  as powder-bed fusion / SLM / blown-powder DED, friction stir deposition, cold spray, polymer printing), return an
  empty `examples` list.
- If a paper compares several processes, include only the defects observed in the wire-arc builds.
- Always name the process in `process`, so it can be checked.

## What counts as a defect example

- One example = one defect type observed in this paper's own experiment. If the paper observed porosity *and*
  spatter, that's two examples. The same defect in two clearly different materials is two examples.
- **Include** a defect only if the authors built or deposited material and saw the defect themselves.
- **Exclude** defects mentioned only in the introduction, literature review, citations or future work.
- **Exclude** purely artificial reflectors (drilled holes, embedded tungsten tubes) used only to test an NDT
  method. But if real defects formed *because of* that embedding, include those, with `induced: true`.
- Review papers: return `"paper_type": "review"` and an empty `examples` list.
- If the paper observed no defects, return an empty `examples` list. That is a valid, useful answer.

## Evidence rules (the claim checker enforces these)

- Every fact needs at least one evidence item: `{"page": n, "quote": "..."}`.
- `quote` must be copied **verbatim** from that page's text: 6 to 30 consecutive words, no paraphrase,
  no ellipses, no joining text from two places. Pick the words that best support the fact.
- `page` is the page the quote is on. Facts often sit near a page break, so check the page of the exact words.
- Don't state anything the quotes don't support. Leave a field null rather than guess.

## Field rules

- `defect_type`, `material`, `process`, `sensor`: use a canonical name from the lists below when one fits.
  If none fits, write a short new name; it will be added as a provisional term.
- `material_detail`: the exact wire or grade as stated (e.g. "ER70S-6, 1.2 mm wire").
- `induced`: true if the authors deliberately caused the defect (contaminants, reduced gas, paused torch,
  pre-drilled holes), false if it arose naturally, null if unclear.
- Detection `timing`:
  - `in_situ`: the sensor measured **during deposition**, with the arc on.
  - `between_layers`: during the build but with the arc off (dwell time scans, layer photos).
  - `post_print`: after the build (CT, sectioning, dye penetrant, visual inspection of the finished part).
  Papers often call between-layer work "in-situ"; go by when the sensor actually ran.
- Detection `purpose`: `detection` if the method shows *whether/where* the defect is; `characterisation` if it
  only explains *what* it is (SEM, EDX, EBSD on a known defect).
- Detection `result`: `detected`, `missed` (the method was used but failed to find this defect), or `partial`.
- Detection `signal`: what changed in the sensor data and in which direction (e.g. "surface reads hotter above
  pores"). Direction matters.
- Name sensor types correctly: a laser-illuminated welding camera (e.g. Cavitar) is a Welding Camera, not a
  Thermal Camera; a pyrometer is a spot temperature sensor, not a thermal camera.
- Mitigation `tested`: true only if the paper tried it and reported the effect; false if only suggested.

## Canonical names

{VOCAB}

## Output format

```json
{
  "paper": {
    "title": "...",
    "authors": ["First Last", "..."],
    "year": 2023,
    "doi": "10.xxxx/... or null",
    "pdf_file": "{PDF_FILE}",
    "paper_type": "experiment | review | thesis | conference | other"
  },
  "examples": [
    {
      "defect_type": "Porosity",
      "mechanism": "short phrase, e.g. humping-induced shielding loss",
      "material": "Mild Steel",
      "material_detail": "ER90S-G, 1 mm wire",
      "process": "Gas Metal Arc Welding (GMAW)",
      "shielding_gas": "Ar + 8% CO2, 20 L/min",
      "induced": false,
      "defect": [{"text": "what the defect looked like / where", "evidence": [{"page": 3, "quote": "..."}]}],
      "causes": [{"text": "...", "evidence": [{"page": 3, "quote": "..."}]}],
      "detections": [
        {
          "sensor": "High-Speed Camera",
          "timing": "in_situ",
          "purpose": "detection",
          "result": "detected",
          "signal": "...",
          "evidence": [{"page": 5, "quote": "..."}]
        }
      ],
      "mitigations": [{"text": "...", "tested": false, "evidence": [{"page": 12, "quote": "..."}]}]
    }
  ]
}
```
