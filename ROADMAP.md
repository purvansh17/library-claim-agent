# Library Contents Claim Agent Submission Plan

Submit by midnight Pacific. Reserve the final 30 minutes for upload and link checks. The scoped demo uses the available physical shelves and non-book items in one phone sweep. Room measurement is out of scope for this submission and its missing results remain visible in the review queue. The full brief calls for 60 books across two shelving units, eight non-book items, and room measurements. [Assignment brief](<Take-Home Assignment_ Library Contents Claim Agent.pdf>)

## Midnight scope

1. **Collect ground truth for the available room.** Hand-count the books, transcribe the legible spines, and list the items. Hand-measure available spines and check prices against actual listings. Record the sample sizes and use the pass bars below to identify incomplete checks, including the omitted room measurements.
2. **Use the matching video and packet.** If the latest sweep was recorded in one take of six minutes or less, pair it with the latest phone evidence archive. Otherwise record one short take with audible guidance, live inventory, and export. Show measurement review flags when the room or shelf edges cannot be framed reliably.
3. **Package the recorded run.** Export its JSON, HTML report, and referenced JPEGs. Add the demo link, private repository link, physical results sheet, architecture note, and failure log. Check the packet evidence and access before sending.

After rehearsal, use **Debug this run** to identify the biggest miss and save its frame, diagnosis, and timing for the failure log. [Run debug guide](README.md#review-a-run)

## Final recording flow

Before recording, open the app on the iPhone and allow camera access. Measure the inside shelf width and hand-count the actual books. Have one book's live new and used listings ready if automatic pricing is unavailable. Run a short screen-recording test with **Microphone** on and replay **Test voice** to confirm the prompts are audible. [Apple's screen-recording instructions](https://support.apple.com/en-euro/guide/iphone/iph52f6e1987/ios)

| Time | What to show |
| --- | --- |
| 0:00–0:20 | Start recording from the app. Select the claim market, tap **Start sweep**, and let the spoken greeting confirm the country and currency and explain the capture. |
| 0:20–1:20 | Enter the measured inside width. Film one or two actual shelf rows straight on, with both inner edges visible. Tap **Scan row** for each. Show spines appearing and title matches filling in. If the agent asks for a closer or steadier view, recapture the same row once in the same sweep. |
| 1:20–1:50 | Switch **Capture** to **Non-book items** and scan one group of objects. Show the list update. If there is an actual print, confirm that in the inventory. |
| 1:50–2:30 | Continue scanning the available shelves and items. Show the room measurement review flag in the report. |
| 2:30–3:00 | If pricing is manual, show a checked offer for an identified book and record the new and used offers if both are ready. Tap **End sweep**. |
| 3:00–5:30 | Let the spoken summary finish. Use **Play summary** if playback needs a tap. Open the report and show the inventory, one price source, any room estimates, a saved frame, and the review queue. Return to the app and download the JSON. Leave the original recording unedited. |

Keep the phone upright. Use **Wide (16:9)** for shelf rows and **Full frame** when a view needs more height. If the paper and surface are fully visible and automatic measurement fails, use **Mark corners** on the saved frame. Otherwise recapture once if time allows. Preserve remaining review flags in the exported packet.

## Scored acceptance checks

The final recorded sweep logged 22 book entries across three rows, compared with a manual count of 21. Eleven titles were identified, and three item entries were priced. Capture took 187 seconds and export took 2.006 seconds. It used 25 SerpApi searches. The Snorlax price range includes a pillow-cover listing and needs review. All spine sizes and room measurements were unavailable. The final results workbook records incomplete checks.

The latest two iPhone sweeps recorded 18 and 34 book entries in 3:31 and 5:15. The 34-entry packet repeats the same shelf under different row numbers, so it is not a verified count of distinct books. The saved spine boxes overlap heavily and some exported dimensions are implausible. New sweeps flag heavily overlapping boxes and withhold their dimensions. Automatic pricing is enabled for the final sweep, and the next live pricing outcome remains to be verified.

Updated November 28, 2026. The brief requires one enclosed room, at least 60 books across two shelving units, and at least eight non-book items. No saved sweep covers that sample. An earlier phone sweep has a visual audit of 19 legible spines on two rows of one unit. Full-room reference measurements and inventory remain open. [Run details](AGENT_SPEC.md#pilot-evidence)

| Milestone | Brief target | Current progress | Next check |
| --- | --- | --- | --- |
| Book count | Within 5% of true count, including stacked books | **19 packet books** and 19 audited legible spines across two retained shelf frames. | Hand-count the entire setup, including ambiguous stacked objects. |
| Title identification | ≥70% of human-legible spines correct and ≤3% confidently wrong | **10/19 correct (52.6%)** on the latest photographed sample. Nine remained unresolved. All ten accepted titles matched the visible spines. | Audit the full physical sample and verify edition/ISBN where supported. |
| Spine dimensions and shelf run | Height and thickness within 15% on 20 hand-measured books. Total run in metres. | **Unavailable.** Both retained frames used 61.5 cm and returned the photo borders as shelf edges. | Report the failed calibration. Validate both dimensions against ruler measurements for a scored run. |
| Book prices | Sourced new and used values in local currency, ±25% on 15 comparable prices, the same ten books in a second market, and labeled conversions where needed | **Live replay verified.** SerpApi priced all eight identified books with new and used offers, including two labeled conversions. Five works had both offers in both markets. Automatic lookup is enabled for the final sweep. | Check pricing in the recorded sweep and check the 15-price sample and ten complete same-book comparisons for full evaluation. |
| Non-book inventory | ≥80% found and correctly categorized. Record dimensions and sourced replacement prices. | The latest packet retained a Yamaha guitar. A second scan of zone 1 replaced the earlier slides entry. | Use a new zone for each distinct view and compare with a hand-list of the room. |
| Floor area | Within 10% of tape-measured area, in m² and ft² | **Unavailable.** The latest photo captured the paper and a patch of floor. The boundaries needed by the single-frame method were outside the image. | Report the coverage limit. Occluded boundaries and tight rooms need a calibrated multi-view or depth-based method. |
| Wall area | Within 15% of tape-measured area, in m² and ft², plus shelving-covered area | **Tested with fixtures.** The prototype uses floor perimeter and height from one wall capture. No completed physical phone packet contains a usable wall estimate. Shelving coverage is limited to the captured wall. | Capture floor-to-ceiling scale in the same sweep, measure wall and shelving areas, and record the limits of rectangular geometry. |
| Time to packet | Under five minutes after End sweep | An earlier pilot took 4:52 to capture and about 0.02 s to export, with recognition complete and zero SerpApi searches. | Time the submission sweep through export with its actual workload. |
| Live sweep and voice | Spoken input and output, capture guidance, corrections, and a live inventory. Capture target under three minutes. | **Partial.** Guided Scan taps, progressive inventory, spoken market confirmation, and a readback of the exported counts are implemented. The shelf-only sweep took 57 s and the shelf-plus-items sweep 193 s. Automatic missed-shelf detection and continuous two-way conversation remain open. | Verify the new greeting and readback are audible on the iPhone recording and show a spoken correction in the inventory. |
| Claim packet | JSON and readable report, line-derived totals, review reasons, and resolvable evidence links | **Exporter working.** Both recent packets include the required keys and valid saved book/item frame references. Unknown numeric values still use zero placeholders in several fields. `unpriced` is an additional item status beyond the brief's list. | Use the exact recorded run, audit unknown values and evidence links, and flag the schema differences in the submission. |

## Measurement and capture

- **Spines.** The brief accepts LiDAR, a known-size reference object, known shelf dimensions, or documented standard book formats. Report how scale was obtained. The current app takes the measured inside width and uses the distance between the detected shelf edges in the frame to convert pixels to centimetres. Book height and thickness are separate outputs. The app sums measured thicknesses for the shelf run. Unreadable books still count and should have dimensions when scale is usable. Missing evidence belongs in the review queue.
- **Room.** Out of scope for the submission. Floor, wall, and shelving-covered areas remain assignment requirements and should be reported as unmeasured when unavailable. The existing experimental modes use a paper reference and need the surface boundaries visible.
- **Framing.** The **Wide (16:9)** setting saves a horizontal photo while the iPhone stays upright. The crop uses the full available image width in portrait. Step back to include both inside shelf edges and check that the spines stay readable. The brief allows targeted recaptures during the sweep and rules out pulling books, scanning barcodes, entering ISBNs, or taking item-by-item photos.

## Submission checklist

The current checklist for the recorded run is in [SUBMISSION_CHECKLIST.md](outputs/cozmo-submission/SUBMISSION_CHECKLIST.md). It links the final packet and evidence, results workbook, architecture note, failure log, source archive and submission draft. The private repository and video exist, while source upload, reviewer access, video sharing and incomplete ground-truth checks still require confirmation.
