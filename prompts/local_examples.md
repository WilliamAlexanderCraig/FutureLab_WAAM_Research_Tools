## Worked examples
Each shows a short excerpt of a real paper and the correct answer for it. Real papers are much longer; the excerpts keep only the text around each quote ([...] marks a cut). Answers are trimmed to two facts per list; for a real paper, include every fact the paper supports.

### Example 1: an in-situ detection
<!-- from an-in-process-multi-feature-data-fusion-nondestructive-testing-approach-for-wire -->
Paper text (excerpt):
```
=== PAGE 4 ===
from 1 to 7 mm is obtained by setting different deposition trajectories. Internal pore defect In the deposition process of single-layer samples, the preset pore is made on the substrate surface, which will be covered by the deposited metal to form internal pores. Surface slag inclusion defect In the deposition process of single-layer and multi-layer samples, to produce the slag inclusion defect. Neither the substrate nor the current deposition layer surface is cleaned. 3. Feature extraction and methodologies The WAAM process is accompanied by rapid changes in heat. It concludes the heat conduction from the deposition layer to the substrate, the heat conduction from the bottom to the surface of the deposition layer, the convective

=== PAGE 6 ===
temperature distributes singularly. For example, the pore defect is thermally insulated, and the thermal conductivity is much smaller than the cladding metal material. The heat is accumulated around the pore resulting in an abnormally high temperature of the surface. The slag inclusion is thermally conductive with a bigger emissivity which results in a smaller temperature in the thermal imager than the normal region. Therefore, according to the different surface temperatures, some characteristics of the defects can be analyzed. To better illustrate the temperature difference between the abnormal region and the normal region, the deposition layer with
```
Answer:
```json
{"paper": {"title": "An in-process multi-feature data fusion nondestructive testing approach for wire arc additive manufacturing", "authors": ["Xi Chen", "Youheng Fu", "Fanrong Kong"], "year": 2022, "doi": "10.1108/RPJ-02-2021-0034", "pdf_file": "An in-process multi-feature data fusion nondestructive testing approach for wire arc additive manufacturing.pdf", "paper_type": "experiment"}, "examples": [{"defect_type": "Inclusions", "mechanism": "slag from uncleaned surfaces", "material": "Mild Steel", "material_detail": "Carbon steel wire and build platform", "process": "Gas Metal Arc Welding (GMAW)", "shielding_gas": "Argon + 10% CO2, 20 L/min", "induced": true, "defect": [{"text": "Surface slag inclusions", "evidence": [{"page": 4, "quote": "Surface slag inclusion defect In the deposition process of single-layer and multi-layer samples"}]}], "causes": [{"text": "Substrate and layer surfaces not cleaned", "evidence": [{"page": 4, "quote": "Neither the substrate nor the current deposition layer surface is cleaned"}]}], "detections": [{"sensor": "Thermal Camera", "timing": "in_situ", "purpose": "detection", "result": "detected", "signal": "Cold spot where slag sits (higher emissivity and conductivity)", "evidence": [{"page": 6, "quote": "The slag inclusion is thermally conductive with a bigger emissivity which results in a smaller temperature in the thermal imager"}]}], "mitigations": []}]}
```

### Example 2: a post-print detection, a cause and a tested fix
<!-- from evaluation-and-optimization-of-a-hybrid-manufacturing-process-combining-wire-arc -->
Paper text (excerpt):
```
=== PAGE 5 ===
are given in Table 1. These factors are coded as –1.68, –1, 0, +1, and +1.68. Speciﬁcally, the ranges of the three deposition parameters are determined based on preliminary experiments, which allow good bead appearance with little spatter and no visible defects. It should be pointed out the bead width is not a constant value along the build direction due to the presence of the stair-stepping effect, as shown in Figure 3d. To address this issue, the average bead width is used, which is deﬁned as the ratio of the cross-section area to the height of the produced wall. Table 1. Coding for factor and level. Symbol Factor Unit Level −1.68 −1 0 1 1.68 Regression

=== PAGE 6 ===
(0 0 0) 10 18 (0 0 0) 1.53 19 (0 0 0) 9.5 19 (0 0 0) 1.52 20 (0 0 0) 10.1 20 (0 0 0) 1.59 According to Column 1–2 in Table 2, 20 sets of deposition experiments were carried out ﬁrst. A total of six layers were deposited in each experiment, as seen in Figure 5a. The bead width along the build direction was measured with the aid of a laser displacement scanner (HG-C1030, Panasonic, 0.01 mm repeatable precision) and then the average value was calculated, as given in Column 3 of Table 2. With the wall structures produced by WAAM, 20 sets of milling experiments were carried out subsequently according to Column 4–5 in Table

=== PAGE 10 ===
Appl. Sci. 2017, 7, 1233 10 of 14 0.35 m/min ≤ TS ≤ 0.6 m/min 1000 rpm ≤ SS ≤ 8000 rpm 1 mm/s ≤ TFR ≤ 5 mm/s and subjected to the constraint function: TW + 1 ≤ 9.73 − 0.58TS + 1.23WFR + 0.21T2 S (i.e., BW) (12) The constraint function (Equation (12)) means that the achieved bead width should be at least 1 mm larger than the target width to ensure that the “stair-stepping effect” can be removed completely. GA is adopted to solve this optimization problem that is based on natural selection and biological evolution [29,30]. GA has become popular in engineering optimization problems for its wide range of precise search and capability of solving complex non-linear
```
Answer:
```json
{"paper": {"title": "Evaluation and Optimization of a Hybrid Manufacturing Process Combining Wire Arc Additive Manufacturing with Milling for the Fabrication of Stiffened Panels", "authors": ["Fang Li", "Shujun Chen", "Junbiao Shi"], "year": 2017, "doi": "10.3390/app7121233", "pdf_file": "Evaluation and Optimization of a Hybrid Manufacturing Process Combining Wire Arc Additive Manufacturing with Milling for.pdf", "paper_type": "experiment"}, "examples": [{"defect_type": "Bead Width Inconsistency", "mechanism": "stair-stepping effect of layer-by-layer deposition producing irregular side surfaces", "material": "Aluminium Alloys", "material_detail": "Al2325 alloy wire, 1.2 mm diameter, on Al2219 substrate", "process": "Gas Metal Arc Welding (GMAW)", "shielding_gas": "Ar, 22 L/min", "induced": false, "defect": [{"text": "Bead width of the deposited six-layer walls was not constant along the build direction, giving irregular side surfaces that needed milling.", "evidence": [{"page": 5, "quote": "It should be pointed out the bead width is not a constant value along the build direction due to the presence of the stair-stepping effect"}]}], "causes": [{"text": "Stair-stepping effect inherent to layer-by-layer deposition.", "evidence": [{"page": 5, "quote": "It should be pointed out the bead width is not a constant value along the build direction due to the presence of the stair-stepping effect"}]}], "detections": [{"sensor": "Laser Line Scanner", "timing": "post_print", "purpose": "detection", "result": "detected", "signal": "Measured bead width varies along the build direction; average value used", "evidence": [{"page": 6, "quote": "The bead width along the build direction was measured with the aid of a laser displacement scanner"}]}], "mitigations": [{"text": "Hybrid process: mill the side surfaces after every six layers, with deposited bead width at least 1 mm larger than the target width so stair-stepping is removed completely; the case study achieved 1.38 µm surface roughness.", "tested": true, "evidence": [{"page": 10, "quote": "the achieved bead width should be at least 1 mm larger than the target width to ensure that the “stair-stepping effect” can be removed completely"}]}]}]}
```

### Example 3: a review paper: the right answer is no examples
<!-- from a-brief-review-on-the-common-defects-in-wire-arc-additive-manufacturing -->
Paper text (excerpt):
```
=== PAGE 1 ===
International Journal of Current Science Research and Review ISSN: 2581-8341 Volume 05 Issue 12 December 2022 DOI: 10.47191/ijcsrr/V5-i12-19, Impact Factor: 5.995 IJCSRR @ 2022 www.ijcsrr.org 4556 *Corresponding Author: Abdulaziz I. Albannai Volume 05 Issue 12 December 2022 Available at: ijcsrr.org Page No.-4556-4576 A Brief Review on The Common Defects in Wire Arc Additive Manufacturing (Review Paper) Abdulaziz I. Albannai Department of Manufacturing Engineering Technology, College of Technological Studies, Public Authority for Applied Education & Training, Kuwait. ABSTRACT: Wire arc additive manufacturing (WAAM) process, which depends on conventional welding arc processes, is a promising option for industries when compared to typical manufacturing processes for assembling large and complicated product s. WAAM process attracting manufacturing industries due to its potential to make
```
Answer:
```json
{"paper": {"title": "A Brief Review on The Common Defects in Wire Arc Additive Manufacturing", "authors": ["Abdulaziz I. Albannai"], "year": 2022, "doi": "10.47191/ijcsrr/v5-i12-19", "pdf_file": "A Brief Review on The Common Defects in Wire Arc Additive Manufacturing.pdf", "paper_type": "review"}, "examples": []}
```
