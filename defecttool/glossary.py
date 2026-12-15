"""What every page, button and label in the explorer means.

One list feeds both the Help page and the tooltips: when the page loads, every button, tab, badge, column
heading and filter label whose text matches an entry here gets that entry's explanation as its tooltip.
Matching ignores case, numbers and brackets, so "Add the 12 ready papers to the database" matches the entry
for "Add the ready papers to the database". To explain a new label, add it here.
"""

from __future__ import annotations

import re

# (section, [(term, explanation, other texts that should show the same tooltip)])
SECTIONS: list[tuple[str, list[tuple[str, str, list[str]]]]] = [
    ("Pages", [
        ("Examples", "Every defect example taken from the papers: one defect seen in one paper, with its material, "
         "process, causes, how it was detected and the quotes that back each claim. Filter on the left.", []),
        ("Defect × sensor", "A grid counting the examples in which each sensor detected each defect (claims judged "
         "unsupported are left out). Filter by when it was detected or by material; click a number to see the examples.", []),
        ("Papers", "Every paper in the database, with its references, and the citation graph. Tick papers to work on "
         "their references or extract them.", []),
        ("Citation graph", "A map of how the papers connect: arrows where one paper cites another, and grey dots for "
         "works that several of your papers cite.", []),
        ("Drag and drop", "A playground of drag-and-drop examples (reordering, sorting into groups, a board, drawing "
         "links, free placement, files from your computer, dragging to other apps, a bin with undo, selecting a range, "
         "resizing panels) on real names and papers. Nothing there is saved or changes the database.", []),
        ("UI kit", "A gallery of interface building blocks for planning the next version of this tool: navigation, "
         "tables, charts, inputs, filters, dialogs, toasts, and embedded PDFs and web pages with highlights and links "
         "to single sentences. Each works on real data; nothing there is saved.", []),
        ("Charts", "Ways to show the database's numbers, grouped by the question each answers: ranked bars, dumbbells, "
         "an evidence-and-gap map, an UpSet plot, a beeswarm, streams and small multiples, a bump chart, treemap and "
         "sunburst, Sankey and alluvial flows, and network views (web, matrix, arcs, chord, bundled edges). Each has "
         "a table view; links to where the ideas came from are at the bottom.", []),
        ("Clipboard", "A dumping ground for links that matter but haven't earned notes yet: paste a link and save it. "
         "Auto tag adds the defect, sensor, material and process names the page mentions (free) and a few topic tags "
         "from Claude, with a line on why it might matter. Tags you add yourself are kept. Kept apart from the paper "
         "database.", []),
        ("Auto tag", "Tag a saved link: vocabulary names found in the page (grey, free) and Claude's topic tags (blue), "
         "about 1.6¢ a link with Claude Opus 5.5 or a twentieth of a cent with Claude Haiku 5.5. Your own tags "
         "(green) are never replaced.", ["Tag again", "Auto tag the untagged"]),
        ("Add papers", "Grow the database, step by step: find new papers, get free copies, get the rest by hand, add "
         "them, extract their defect details. The number is how many things are waiting.", []),
        ("Jobs", "Everything running in the background, with live progress, Stop, and the full log of every job, "
         "including finished ones. The number is how many are running or waiting.", []),
        ("Help", "This page: what every page, button and label means.", []),
    ]),
    ("Add papers, step by step", [
        ("Find", "Step 1: find papers you don't have, in your papers' reference lists or by web search.", ["Find new papers"]),
        ("Free copies", "Step 2: check each suggestion for a legal free PDF and download it. The list of suggestions "
         "is here too, to dismiss what isn't relevant.", ["Get free copies"]),
        ("By hand", "Step 3: papers with no free copy, with links to get them and a box to drop the PDFs into.",
         ["Get the rest by hand"]),
        ("Add", "Step 4: turn suggestions that have a PDF into papers in the database.", ["Add to the database"]),
        ("Extract", "Step 5: extract the defect details of the new papers.", []),
        ("See the results", "Where new examples show up: Examples and Defect × sensor.", []),
        ("← Add papers", "Back to the step-by-step page.", []),
        ("← Papers", "Back to the list of papers.", []),
        ("Citation graph", "A map of how the papers connect: arrows where one paper cites another, and grey dots for "
         "works that several of your papers cite.", []),
        ("Web search", "Search OpenAlex, an open index of about 250 million papers, and put relevant results on the "
         "list of suggestions.", []),
    ]),
    ("Buttons", [
        ("Search", "Run the search, or apply the filters.", []),
        ("Check references for new papers", "Read every reference of every paper (no internet needed, a second) and "
         "put the WAAM-looking ones you don't have on the list of suggestions.", []),
        ("Search the web", "Search OpenAlex for these words; you pick which results to keep.", []),
        ("Get free PDFs for all", "Look for a legal free copy of every unchecked suggestion and download it. Several "
         "are checked at once; Stop keeps what's done.", []),
        ("Look through the list first", "Open the list of suggestions, to dismiss any that aren't relevant before "
         "getting their PDFs.", []),
        ("See all suggestions", "Every paper on the list of suggestions, whatever its status.", []),
        ("Open the list and drop box", "The papers with no free copy, with links to get each one and a box to drop "
         "the PDFs into.", []),
        ("Add all", "Add every paper that has a PDF to the database.", []),
        ("Choose which", "Pick papers one by one instead of all at once.", []),
        ("Extract all", "Extract the defect details of every paper waiting for it, with the model chosen beside it. "
         "Shows the cost and asks first.", []),
        ("read them with OCR", "Read the scanned papers' pages with OCR so they can be extracted.", ["read it with OCR"]),
        ("Clear", "Remove all filters.", ["Clear filters"]),
        ("Filter", "Show only the rows that match.", []),
        ("Find references online", "For the ticked papers: look up each reference's DOI (Crossref) and whether a legal "
         "free copy exists (OpenAlex). Downloads nothing.", []),
        ("Download free PDFs", "Download the legal open-access copies that 'Find references online' found, into "
         "data/refs/.", []),
        ("Extract defect details", "Send the paper's text to the chosen model, which drafts its defect examples with "
         "quotes. Every quote is then checked against the paper before anything is added. Costs money with Claude.",
         ["Re-extract defect details"]),
        ("Select papers needing extraction", "Tick every paper that hasn't had its defect details extracted yet.", []),
        ("Select all", "Tick every row on the page.", ["Select all shown"]),
        ("Add ticked as papers", "Turn the ticked downloaded references into papers in the database. They then wait "
         "for the extraction step.", ["Add ticked references as papers"]),
        ("Check all references again", "Re-read every reference's title for WAAM topics and update the suggested pile. "
         "Takes a second, needs no internet; papers you dismissed stay dismissed.", []),
        ("Find and download free PDFs", "For the ticked suggestions: find the DOI if it's missing, look for a legal free "
         "copy (OpenAlex, Semantic Scholar) and download it. Several papers are checked at once.", []),
        ("Check unchecked suggestions for free copies first", "Run 'Find and download free PDFs' on every suggestion "
         "not checked yet. Those with no free copy then appear on this page.",
         ["Check unchecked suggestion for free copies first"]),
        ("Add to the database", "Turn the ticked downloaded suggestions into papers. They then wait for the "
         "extraction step.", []),
        ("Add the ready papers to the database", "Turn every suggestion with a PDF (downloaded or yours) into a paper "
         "waiting for extraction.", ["Add the ready paper to the database"]),
        ("Dismiss (not relevant)", "Hide the ticked papers from the pile. They stay hidden on later checks; the "
         "Dismissed tab lists them.", []),
        ("Put back on the pile", "Undo a dismissal.", []),
        ("Put ticked on the suggested pile", "Add the ticked search results to the suggested pile.", []),
        ("Add PDFs you have…", "Upload PDFs to the inbox. Each is matched to its paper by the DOI or title on its first "
         "pages; PDFs that match nothing on the pile become new papers.", []),
        ("Check the inbox", "Match the PDFs in data/inbox (and INBOX_DIR, if set) to suggested papers.",
         ["Check the inbox waiting"]),
        ("Upload…", "Attach a PDF you got yourself to this paper. You can also drag the file onto the row.", []),
        ("choose files", "Pick PDFs from your computer instead of dragging them in.", []),
        ("copy title", "Copy this paper's title, e.g. to paste into your library's search.", []),
        ("Read scanned pages (OCR)", "Read this PDF's scanned pages with OCR (Tesseract, on this Mac; free). "
         "If that gives usable text, the paper is marked as needing extraction.", []),
        ("Tidy the list", "Merge duplicate entries (the same paper as a looked-up title and as printed in reference "
         "lists, or with a cut-off DOI) and take off papers already in the database. Runs by itself after every change "
         "to the list; entries with two different DOIs are never merged. A paper added from a PDF with no usable title (named "
         "after its file, like \"2010-03-Almeida\") is checked against the references as printed: if one's title heads "
         "the paper's first page, the paper takes that title and every printing of the reference comes off the list.", []),
        ("Collect batch results", "Save and check the replies of batches that have finished.", []),
        ("Cancel batch", "Stop a batch. Papers it has already finished can still be collected (and are charged).", []),
        ("Stop", "Stop the running job once the papers already in progress are done. Everything finished is kept; "
         "the rest stay as they were.", []),
        ("Hide", "Hide this panel. The job keeps running.", []),
        ("Reload page", "Reload to show what the job changed.", []),
    ]),
    ("Links", [
        ("DOI", "Open the paper's page at its publisher (through its DOI).", []),
        ("PDF", "Open the PDF.", []),
        ("p12", "Open the PDF at the page the quote cites.", []),
        ("Publisher", "Open the paper's page at its publisher. With university access you can often download it there.", []),
        ("free copy", "A legal open-access copy listed for this paper. Opens in your browser, which some sites allow "
         "even when they refuse the tool.", []),
        ("Google Scholar", "Search Google Scholar for this exact title. Often finds the author's own copy on a "
         "university or ResearchGate page.", []),
        ("Library", "Open the paper through your university library's access (set LIBRARY_PROXY in .env).", []),
        ("References", "This paper's reference list, with what was found online for each one.", ["refs"]),
        ("older view: downloaded references only", "The previous version of the Suggested page: only references whose "
         "PDFs were already downloaded.", []),
    ]),
    ("Example labels", [
        ("verified", "Every quote was found on its cited page, and no check raised a concern.", []),
        ("flagged", "Needs a human look: a quote wasn't found where it was cited, a name isn't in the vocabulary, or a "
         "check found a claim the quote may not support. 'Why flagged' under Evidence says which.", []),
        ("natural", "The defect happened on its own during the experiment.", []),
        ("induced", "The defect was made on purpose (e.g. contaminated plate, gas switched off) to test a sensor.", []),
        ("unclear", "The paper doesn't say whether the defect was natural or made on purpose.", []),
        ("Origin", "Whether the defect was natural, made on purpose (induced) or unclear.", []),
        ("characterisation", "The sensor described or measured a defect already known (e.g. CT, microscopy), rather "
         "than finding it.", []),
        ("In-situ", "Detected while the layer was being deposited.", []),
        ("Between layers", "Detected between layers, with deposition paused.", []),
        ("Post-print", "Detected after the build was finished.", []),
        ("Any time", "Any detection timing: in-situ, between layers or post-print.", []),
        ("detected", "The paper reports the sensor found the defect.", []),
        ("partial", "The sensor found the defect only sometimes, or only some kinds of it.", []),
        ("missed", "The paper reports the sensor did not find the defect.", []),
        ("tested", "A fix the paper actually tried.", []),
        ("suggested", "A fix the paper proposes but didn't try.", []),
        ("Gas", "The shielding gas used.", []),
        ("Why flagged", "The checks that flagged this example.", []),
        ("Judge", "The verdict of a second reading that checked whether the quote supports the claim.", []),
        ("Evidence", "Each claim with the quotes and page numbers that back it.", ["Evidence facts"]),
        ("Defect", "The defect type (as a filter), or, under Evidence, the claim describing the defect itself.", []),
        ("Cause", "What the paper says caused the defect.", []),
        ("Detection", "A sensor or test used on the defect, and how it did.", []),
        ("Mitigation", "A way to prevent or reduce the defect.", []),
    ]),
    ("Quote and support checks", [
        ("quote found", "The quote was found word for word on the page it cites.", []),
        ("found on p", "The quote is in the paper, but on a different page from the one cited.", []),
        ("quote not found", "The quote couldn't be found in the paper. The claim may be made up or misquoted.", []),
        ("supported", "The quote backs the claim.", []),
        ("partly supported", "The quote backs part of the claim.", []),
        ("unsupported", "The quote doesn't back the claim. Unsupported detections are left out of the counts.", []),
        ("suspect", "An automatic check found something to look at: e.g. a number in the claim isn't in the quote, "
         "or the quote doesn't name the defect.", []),
        ("not judged", "No support check has been run on this claim yet.", []),
    ]),
    ("Paper labels", [
        ("from references", "Added from another paper's reference list.", []),
        ("from web search", "Added from a web search.", []),
        ("added by hand", "A PDF you dropped in that wasn't on the suggested pile.", []),
        ("outside wire-fed scope", "The paper's process isn't wire-fed (e.g. powder bed, blown powder, friction stir), "
         "so its examples are kept in the draft but not added to the database.", []),
        ("wire-laser / EB", "A paper on wire-fed additive manufacturing where a laser or electron beam melts the wire "
         "(WLAM, wire-laser DED, wire EBAM) rather than an arc. Its examples are in the database, tagged, and the "
         "analysis pages (Defect × sensor, Equipment, Cameras, Microphones, Accuracy) can leave them out.", []),
        ("no readable text", "The PDF has (almost) no text layer, usually because it's a scan. Use 'Read scanned "
         "pages (OCR)'; extraction won't send it until then.", []),
        ("text read by OCR", "Some pages had no text layer and were read by OCR, so the odd word may be misread. "
         "Quotes are checked against this OCR text.", []),
        ("Extracted by", "Which model drafted the paper's defect examples (hover for the full name and date). Pick one "
         "to list only its papers, and re-extract them with another model.", []),
        ("Claude", "Extracted live with the Claude API (Opus 5.5).", []),
        ("Claude (batch)", "Extracted with the Claude Batch API (Opus 5.5, half price).", []),
        ("by hand (Claude Code)", "Drafted in a Claude Code session, before the automatic extraction existed.", []),
        ("Re-extract all", "Extract these papers again with the model chosen beside it. Their current drafts are kept "
         "in data/drafts/archive/, so the two can be compared.", []),
        ("needs extraction", "The defect details haven't been extracted yet.", ["not extracted"]),
        ("in a batch", "Sent to the Claude Batch API; waiting for 'Collect batch results'.", []),
        ("none", "Extracted, but the paper reports no defects of its own (e.g. a review or a software paper).", []),
        ("PDFs", "How many of this paper's references have been downloaded.", []),
        ("free", "How many of this paper's references have a free copy found but not downloaded.", []),
        ("experiment", "Paper type: original experimental work.", []),
        ("review", "Paper type: a review of other work.", []),
        ("thesis", "Paper type: a thesis.", []),
        ("conference", "Paper type: a conference paper.", []),
        ("other", "Paper type: anything else (e.g. a book chapter).", []),
    ]),
    ("Reference statuses", [
        ("PDF downloaded", "A legal free copy has been downloaded.", []),
        ("open-access copy found", "A legal free copy exists but hasn't been downloaded yet.", []),
        ("download failed", "A free copy is listed, but the site refused the download or sent a web page instead of "
         "the PDF. Opening the link in your browser often works.", []),
        ("paywalled / no free copy", "No legal free copy is known.", []),
        ("not found online", "No DOI could be found for this reference.", []),
        ("not looked up yet", "'Find references online' hasn't been run for this reference.", []),
        ("in database", "This paper is already in the database.", []),
        ("DOI via Crossref", "The DOI wasn't printed in the reference; Crossref matched it from the text.", []),
    ]),
    ("Suggested pile", [
        ("To check", "Suggestions not yet checked for a free copy.", ["to check"]),
        ("Ready to add", "Suggestions with a PDF (downloaded or yours), ready to become papers.", ["ready to add"]),
        ("No free copy", "Suggestions with no legal free copy, or whose download failed. Get these by hand.",
         ["no free copy"]),
        ("Added", "Suggestions now in the database.", []),
        ("Dismissed", "Suggestions you marked as not relevant.", ["dismissed"]),
        ("All", "Everything on the pile.", []),
        ("as printed in the reference list", "Not looked up yet, so this is the reference as printed: authors, "
         "title and journal together.", []),
        ("cited by of your papers", "How many papers in the database cite this one. Most-cited come first.", []),
        ("site blocks scripts", "A free copy exists, but the site refuses the tool. Open 'free copy' in your browser, "
         "save it, and drop it here.", []),
        ("your copy attached", "Your PDF is attached; the paper is ready to add.", []),
        ("on the pile", "Already on the suggested pile.", []),
        ("free to read", "Free to read at the publisher, but no direct PDF link is listed.", []),
        ("PDF link", "A direct link to a legal free PDF.", []),
        ("defect or sensing topics only", "Show only suggestions whose title mentions defects or sensing.", []),
        ("Quick check", "A cheap first read (Claude Haiku, or the local LLM) that says whether a paper has defect "
         "examples worth a full extraction: yes, unsure or no. Only yes and unsure go on to the full (Opus) extraction; "
         "the no's are listed with the reason and can still be extracted by hand.", []),
        ("check: skip", "The quick check found no defect examples to extract (a review, a simulation, a non-arc process, "
         "or no defects reported). It can still be extracted by hand.", []),
        ("Authors", "Where the papers come from: each paper's authors and their institutions (from OpenAlex). "
         "Universities and authors are ranked by how many papers they're on; a paper counts once per institution.", []),
        ("First author", "How many of an author's papers list them first.", []),
        ("only papers with defect examples", "Count only papers that have at least one defect example in the database.", []),
        ("Backup", "Copy the database and papers to a folder you choose (an external drive, a synced folder). Each "
         "backup is a new dated folder or .zip, so older ones are never overwritten.", []),
        ("Choose folder…", "Opens the Mac's folder picker to choose where backups go. The choice is remembered.", []),
        ("Back up now", "Starts the backup as a job (see the Jobs tab); it checks there's enough free space first, and "
         "copies the database safely even while other jobs run. Stop leaves an unfinished '.partial' copy.", []),
        ("Equipment", "Equipment the authors used (power sources, robots, cameras, sensors, DAQ, scanners, NDT, "
         "microscopes, test machines, software), read from each paper in a separate pass with the make and model "
         "where given. It doesn't touch the defect extraction.", []),
        ("Read the remaining papers", "Reads the papers not yet read for equipment, with the model you pick. You see "
         "the estimated cost first. Each item needs a quote, and its make and model must be printed in the paper.", []),
        ("with a model number", "Show only equipment the paper names down to the model (e.g. Cavitar C300).", []),
        ("Cameras", "The cameras used to watch the process in situ, one row per camera: make and model, resolution, "
         "frame rate, mounting (tool head or fixed), distance, viewing angle, lens and filters, lighting, exposure and "
         "triggering, what the images show, how they were analysed, and the dataset. Read in a separate pass from "
         "the papers with an in-situ camera detection; it doesn't touch the defect extraction.", []),
        ("tool head", "The camera moves with the torch or deposition head (on the torch, the robot's end effector or "
         "the head). 'fixed' means it stays in one place while the torch moves.", []),
        ("Download as CSV", "The camera or microphone table (with the filters you've set) as a spreadsheet, every field "
         "included.", []),
        ("Microphones", "The microphones, contact acoustic emission sensors and accelerometers the authors used, one row "
         "per sensor: make and model, type, in situ or after the build, frequency range, sample rate, placement (tool "
         "head, fixed, on the part, on the table), distance and angle to the arc, the acquisition chain (DAQ, amplifier, "
         "filters, sync), how the signal was analysed, the frequency bands that mattered, the defects, and the issues "
         "the authors report. Read in a separate pass; it doesn't touch the defect extraction.", []),
        ("acoustic emission (AE) sensor", "A contact sensor (usually piezoelectric) fixed to the part, substrate or "
         "table that picks up high-frequency elastic waves (roughly 20 kHz to 1 MHz) travelling through the metal, "
         "unlike a microphone, which hears sound in the air (roughly 20 Hz to 20 kHz).", []),
        ("Accuracy", "How well each paper's own detection methods performed, as the paper reports it: accuracy, "
         "precision, recall, F1, AUC, mAP, IoU or error, with the model, the task, what it was evaluated on (held-out "
         "test set, cross-validation, ...), the dataset and the caveats the authors state. Each result is tied to "
         "one of the paper's detection examples. Read in a separate pass; it doesn't touch the defect extraction.", []),
        ("no baselines", "Show only each paper's proposed (or only) method, leaving out the models it was compared "
         "against.", []),
        ("held-out test set", "Data kept apart while the model was trained and used only to measure it. Figures on "
         "the training data, or with no test set stated, are usually higher than the method would do on new data.", []),
        ("Issues the papers report", "Problems or limitations the authors state with their cameras or microphones "
         "(arc glare, spatter, background noise, sensor placement, ...), grouped into a fixed set of categories by "
         "Claude Haiku and shown as a table and a pie. 'Group them now' sorts any issues not grouped yet.", []),
        ("Datasets", "The data the machine-learning papers trained or tested on (and datasets that data papers publish): "
         "what it is, how big, whether it's published (public link, on request, not shared, not stated), where, the "
         "link and whether it still opens, and the authors' code. Read in a separate pass.", []),
        ("Relevance", "Which papers are WAAM defect papers. Claude Haiku reads the start and the conclusions of each "
         "paper and says which process it is about (WAAM, arc welding, wire-laser / EB AM, other metal AM, other) and "
         "how central defects are (central, mentioned, none). 'WAAM defect paper' = WAAM with defects central; "
         "'related' = WAAM that only mentions defects, or arc welding or wire-laser / EB AM with defects central; "
         "'not relevant' = the rest. Read in a separate pass; it changes nothing else.", []),
        ("public link", "The paper gives a link or DOI where the data can be downloaded (links in the reference list "
         "count). 'works' means the link opened when it was checked; 'unknown' means the site refused or timed out.", []),
        ("Useful bands", "Frequency bands a paper found linked to the process or the defects (e.g. 3.15-4 kHz), as "
         "printed. Not the sensor's own range.", []),
        ("checked only", "Show only equipment whose quote, make and model were all found in the paper.", []),
        ("Defect group", "Defects grouped by kind (internal voids, cracks, bead geometry, surface, ...), as set in "
         "vocab/groups.yaml. In the matrix, click a group to unfold it into its defects.", []),
        ("Sensor group", "Sensors grouped by how they sense (electrical, acoustic, vision, thermal, NDT, ...), as set "
         "in vocab/groups.yaml. In the matrix, click a group to unfold it into its sensors.", []),
        ("Unfold all", "Show every defect and sensor in the matrix, under their groups.", []),
        ("Fold all", "Fold the matrix back to groups only.", []),
        ("Not in a group yet", "Defects or sensors (often new names the extractor added) not listed in "
         "vocab/groups.yaml. They're counted under Other until you add them.", []),
        ("cited by 2+ of your papers", "Show only papers that at least two papers in the database cite.", []),
        ("Copy the next DOIs for Zotero", "Copies the DOIs of the next papers in the list (top first, skipping ones "
         "copied before), to paste into Zotero's Add Item by Identifier. Zotero's Find Full Text then fetches the "
         "PDFs through your university's access.", []),
        ("Your Zotero library and the database", "How many papers in your Zotero library are in the database, and "
         "where the rest stand: copied in and ready to add, a PDF in Zotero not copied in yet, or no PDF in Zotero.", []),
        ("Add the from Zotero to the database", "Copies in the PDFs from Zotero that aren't in the database yet and adds "
         "them; papers that weren't on the list are added as new papers. Zotero itself isn't changed.", []),
        ("sent to Zotero", "Its DOI was copied for Zotero. In Zotero, Find Full Text, then Check Zotero here.", []),
        ("Zotero found no PDF", "Its DOI was sent to Zotero and the item is in your Zotero library, but Zotero has no PDF "
         "for it (Find Full Text found none). It stays on this list: try the library proxy or Publisher link, ask a "
         "librarian or the authors, or drop the PDF here if you get it another way.", []),
        ("PDF in Zotero", "Zotero has a PDF for it that hasn't been copied in yet: press Check Zotero.", []),
        ("Publisher and repository APIs", "Elsevier's and Wiley's text-and-data-mining APIs (PDFs of papers your "
         "university subscribes to, on campus or VPN) and CORE (repository copies). Each needs a free key in .env.", []),
        ("Try the APIs for", "Asks each API that could have the paper, once per paper. A first-page preview (what "
         "Elsevier sends without access) is thrown away.", []),
        ("Check my Zotero library for these papers", "Reads a copy of Zotero's database to find each PDF's DOI and "
         "title, and copies in the PDFs that match a paper on the list. Nothing of Zotero's is changed. Sets "
         "ZOTERO_DIR in .env.", []),
        ("priority papers", "About defects or sensing, and cited by 2+ of your papers: the ones most worth getting "
         "first.", []),
        ("Open the most important first", "Opens free copies cited by 3 or more of your papers as tabs in your "
         "browser, the ones cited by the most of your papers first (ties: defect or sensing topics first), skipping "
         "ones opened before. Papers cited by fewer than 3 of your papers are never opened by this button.", []),
        ("Open the next publisher pages", "For papers with no free copy: opens the publisher page (the DOI link, or "
         "through your library proxy if one is set) of the next 5/10/20 in the list as tabs in your browser, most cited "
         "first, skipping ones opened before. On the university network or VPN the page usually offers the PDF; save "
         "it to Downloads and it's matched to its paper.", []),
        ("publisher page opened", "Its publisher page was opened in your browser. Save the PDF to Downloads (or drop "
         "it here) and it's matched to the paper.", []),
        ("Open the next in the list", "Opens the next free copies in the list as tabs in your default "
         "browser, skipping ones opened before. Save each PDF to Downloads and it's matched to its paper.", []),
        ("opened in your browser", "Its free copy was opened as a tab in your browser. Save the PDF to Downloads "
         "(or drop it here) and it's matched to the paper.", []),
        ("Check my Downloads folder for these papers", "Reads PDFs saved to Downloads in the last 60 days and "
         "copies in the ones that match a paper on the list. Nothing in Downloads is moved or deleted. Sets "
         "INBOX_DIR in .env.", []),
        ("Papers without a free copy: get them yourself", "How to get paywalled papers through your library or "
         "Google Scholar, and how to hand the PDFs to the tool.", []),
        ("couldn't search", "The web search failed; the message says why (often the free daily budget).", []),
    ]),
    ("Why suggested (topic tags)", [
        ("WAAM / arc AM", "Mentions wire-arc additive manufacturing or arc-based directed energy deposition.", []),
        ("arc process", "Mentions an arc process: GMAW, TIG, CMT, plasma arc, metal transfer.", []),
        ("welding", "Mentions welding.", []),
        ("additive manufacturing", "Mentions additive manufacturing or 3D printing.", []),
        ("defects", "Mentions a defect: porosity, cracks, lack of fusion, spatter, humping, distortion…", []),
        ("sensing / NDT", "Mentions sensing, monitoring or testing: cameras, acoustic, ultrasound, infrared, X-ray, "
         "machine learning on signals…", []),
        ("process", "Mentions the process itself: bead, melt pool, deposition, heat input, shielding.", []),
        ("materials", "Mentions a material: steel, aluminium, titanium, nickel alloys…", []),
        ("non-arc process", "Mentions only a non-arc process (laser, powder, friction stir…), so it's outside the "
         "wire-arc scope and never suggested.", []),
        ("no arc process mentioned", "No wire-arc process is named, so it isn't suggested.", []),
    ]),
    ("Extraction options", [
        ("Claude API (Opus 5.5), several at once", "Live extraction with Claude: about $0.20 a paper, 4 papers at a "
         "time, results in minutes.", []),
        ("Claude Batch API (half price, results within ~1 h)", "Half price, but results arrive later (usually within "
         "an hour, at most 24 h); then press 'Collect batch results' on the Papers page.", []),
        ("Local LLM (LM Studio)", "Free, using the model loaded in LM Studio on this Mac, but slow (minutes per paper) "
         "and less thorough.", []),
        ("batch", "Papers sent to the Claude Batch API, waiting to be collected.", []),
        ("ready", "The batch has finished: press 'Collect batch results'.", []),
    ]),
    ("Job panel", [
        ("queued", "Waiting for a job of the same kind to finish (two extractions, or two reference lookups, take "
         "turns). Jobs of different kinds run at the same time.", []),
        ("running", "The job is working; its log is below.", []),
        ("done", "The job finished. Reload the page to see the changes.", []),
        ("error", "The job stopped with an error; the log shows it. Anything finished before it was kept.", []),
        ("stopped", "You stopped the job. Everything it finished was kept; the rest was left as it was.", []),
        ("interrupted", "The explorer was restarted while this job ran. Everything it finished was kept; run it again "
         "for the rest.", []),
        ("Full log", "Every line the job wrote, as it ran.", ["Full log lines"]),
        ("Jobs tab", "Open the Jobs tab: live progress and full logs.", []),
        ("Running now", "Jobs running or waiting their turn.", []),
        ("Finished", "Jobs that have ended, newest first.", []),
    ]),
    ("Columns and filters", [
        ("Material", "The material deposited. On Defect × sensor, show only examples in that material; the number "
         "in brackets is how many examples it has.", []),
        ("All materials", "Count examples in every material.", []),
        ("Process", "The deposition process (GMAW, CMT, plasma arc, TIG).", []),
        ("Detected by sensor", "Only examples where this sensor detected the defect.", []),
        ("Sensor", "The sensor or test used on the defect.", []),
        ("Sensor type", "The sensor's family: acoustic, optical, thermal, electrical, geometry, NDT…", []),
        ("Detected when", "When the detection happened: in-situ, between layers or post-print.", ["When"]),
        ("Verified only", "Hide flagged examples.", []),
        ("Result", "Whether the sensor detected the defect.", []),
        ("Signal", "What in the sensor's data showed the defect.", []),
        ("Why suggested", "The topic words in the title (and abstract, for web results) that made it a suggestion.", []),
        ("Found in", "Where the suggestion came from: your papers' reference lists or a web search.", []),
        ("Cited by", "How many of your papers cite it.", []),
        ("Get it", "Ways to get the paper by hand.", []),
        ("Free copy", "Whether a legal free copy is listed.", []),
        ("Status", "Where this item stands.", []),
        ("Links", "Ways to open or get the paper.", []),
        ("Type", "The kind of paper: experiment, review, thesis, conference or other.", []),
        ("Paper", "The paper's title, authors, year and journal.", []),
        ("Examples (column)", "How many defect examples were taken from this paper.", ["Examples"]),
        ("#", "The reference's number in the paper's own list.", []),
        ("Reference", "The reference as printed in the citing paper, or its title once looked up.", []),
        ("Year", "Year of publication.", []),
        ("from year", "Only papers published in or after this year.", []),
        ("free to read only", "Only papers with a legal free copy.", []),
        ("hide papers already in the database or on the list", "Leave out results you already have, so only new "
         "papers are shown. The line above the results says how many were hidden.", []),
        ("results", "How many results to fetch. Over 200 takes more than one request to OpenAlex (each about a tenth "
         "of a cent of the free daily budget).", []),
        ("relevance", "Best matches first.", []),
        ("newest", "Most recent first.", []),
        ("most cited", "Most cited first.", []),
        ("Papers only", "Hide the works your papers cite, showing only the papers in the database.", []),
        ("Hide titles", "Hide the paper titles on the citation graph to see its shape. Hover over a dot to see its "
         "title; the choice is remembered.", []),
        ("Shared references cited by at least N papers", "On the citation graph: show a cited work only if at least "
         "this many of your papers cite it. Higher numbers give a less crowded graph.", ["papers"]),
    ]),
]


def norm(text: str) -> str:
    """How a label is matched: lower case, without numbers, brackets, $ and ellipses."""
    t = re.sub(r"[0-9$()…]+|\.\.\.", " ", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip(" ·:—-")


def vocab_tips(con) -> dict[str, str]:
    """Tooltips for vocabulary terms (defect and sensor names, e.g. the Defect × sensor headings), from the
    database: other names a term is matched by, a sensor's type, and whether it's a new, provisional term."""
    out = {}
    rows = con.execute("SELECT t.id, t.kind, t.name, t.category, t.provisional, group_concat(a.alias, '|') aliases "
                       "FROM terms t LEFT JOIN term_aliases a ON a.term_id = t.id "
                       "WHERE t.kind IN ('defect', 'sensor') GROUP BY t.id").fetchall()
    for r in rows:
        aliases = [a for a in (r["aliases"] or "").split("|") if a and a != r["name"].lower()][:6]
        what = "Defect type" if r["kind"] == "defect" else f"Sensor ({r['category'] or 'type not set'})"
        text = what + (". Also matched as: " + ", ".join(aliases) if aliases else "") + "."
        if r["provisional"]:
            text += " New: not in the vocabulary yet (vocab/*.yaml), so examples using it are flagged until it's added."
        out.setdefault(norm(r["name"]), text)
    return out


def tips() -> dict[str, dict[str, str]]:
    """{"nav": {...}, "other": {...}}: normalised label text -> explanation. Links in the top menu match only page
    names, everything else only the other sections ("Suggested" is a page, "suggested" also a kind of fix)."""
    out = {"nav": {}, "other": {}}
    for section, entries in SECTIONS:
        target = out["nav"] if section == "Pages" else out["other"]
        for term, text, also in entries:
            for label in [term, *also]:
                target.setdefault(norm(label), text)
    return out
