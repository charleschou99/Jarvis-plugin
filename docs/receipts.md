# Claim receipts

## For researchers

**What it does.** With this feature on, a page Jarvis builds shows how each number on it was checked and who did each step: Jarvis, the assistant in the chat, or you on the review page. Jarvis prints every calculated number itself, from a calculation it ran on your data. A quoted fact is printed next to the exact words it was found in. An opinion is labelled as one. If the page holds a number that Jarvis cannot account for, Jarvis does not build it and says which line is the problem.

**What it does not do.** The labels help your own checking when the assistant is working honestly. They are not proof. The feature does not prove that a number is right or that a sentence means what its numbers support, and it does not stop an assistant that sets out to mislead you: four independent tests each found ways to do that, listed under [what it cannot tell you](#what-it-cannot-tell-you). It is experimental. What it does is keep the assistant's work labelled as the assistant's, so that you can see what nobody but the assistant has looked at, and check it yourself on the review page.

You do not type commands. You talk to the assistant in the chat window, and it does every step through Jarvis. The decisions are yours: you make them in the chat, or, for the strongest record, on the review page that Jarvis opens in your browser.

### Turn it on

The feature is off by default. It is one setting, titled **Show how each number was checked**.

- **Claude Desktop:** the Jarvis extension's settings have a switch with that title.
- **Claude Code:** the app asks for the same option when the plugin is enabled, and lists it with the plugin's options afterwards.

After you change the setting, restart the app so that Jarvis restarts. Where each setting sits inside each app has not been verified, so look for the title. Other apps (Cursor, ChatGPT, a terminal) need whoever installed Jarvis to switch it on. See the developer half below.

### Your Jarvis folder

Jarvis reads your files from one folder only: a folder named `Jarvis` in your Documents. Jarvis creates it the first time it is needed. Put your data files and saved copies of sources there. A data file is a table saved from your spreadsheet program as "CSV UTF-8", with the column names in the first row. Files anywhere else are refused.

### The review page

The review page is a page in your web browser that Jarvis itself shows, on this computer only. Its address starts with `http://127.0.0.1`, which means the page never leaves your computer. When the assistant asks Jarvis for a decision of yours, the page opens on its own. There is nothing to install and no command to type. If it does not open, the assistant gives you the link to click.

The page shows exactly what you are deciding on and ends with two buttons, **Approve** and **Decline**. It is used for four decisions:

- **A data file.** It shows what the assistant says the file is, every warning Jarvis raised, rows from the file (the first three, the last three and fourteen that Jarvis picks at random, so nobody chose them), a count of every column, and a link to the whole file.
- **A saved source.** It shows where the assistant says the copy came from, every warning, and the whole saved copy as plain text. Anything a browser would hide, such as hidden text, comments in a web page or invisible characters, is made visible and marked. If the saved web page carries styling or scripts, which can hide text or shrink it to nothing, the page says that Jarvis cannot tell which words a browser would show, marks the styled text, and asks you to compare with the real page in your own browser.
- **Making your choices final.** It shows the choices and how the data was divided.
- **Signing a number.** It shows the number, its description as the assistant wrote it, both calculations in full, the notes Jarvis made about them, and which data they read. The second calculation shown is the first one that was sent, because that is the one the number's receipt stands on.

**Warnings need your own answers.** For a data file or a saved source, the page asks you every warning Jarvis raised, even one the assistant already answered in the chat. The assistant's answers are shown next to the warning and marked as the assistant's words, not yours. **Approve** is refused until you have answered every warning yourself.

**What the page can and cannot prove.** The page says it at the top: Jarvis records that a decision came through the page, but any program on this computer, the assistant included if it can run commands or use a browser, could open the page and press a button too. Decide there only yourself.

**Your decision and the chat.** A decision on the review page is recorded as yours. A yes you give in the chat is recorded too, but as recorded by the assistant, because Jarvis cannot tell your yes from the assistant typing one. Only the review page can sign a number. A yes in the chat never hides or replaces your decision on the page:

- If you decline on the page, the receipt says so, even when the assistant said yes in the chat.
- If something you approved on the page changes afterwards, the receipt says that no approval of yours carries it any more.
- If you make your choices final on the page only after the part kept aside was read, the receipt says so.

If what the page showed changes before you decide, the page refuses your decision and says it is out of date. Ask the assistant for a new one. Declining records that you did not approve. When you have decided, go back to the chat and tell the assistant.

### What you do

To start, say something like: "Jarvis, I want proof for every number. Use the file sales.csv in my Jarvis folder."

1. **Put the data file in your Jarvis folder** and ask the assistant to use it.
2. **Read what Jarvis found.** The assistant reports a headline (rows and columns), any warnings, any notes and anything that blocks. A warning might say that a column holds the same value on every row, or that two names have identical rows and may be the same thing listed twice. A note needs no decision. A block means the file must be fixed first.
3. **Decide on the data.** Ask for the review page and decide there, answering each warning in your own words. You can instead say yes in the chat. Asking the assistant to look at or analyse a file is not approval.
4. **Say where the working part of the data ends.** Give a date or a share of users. Jarvis keeps the rest aside, locked, for one fair final test.
5. **Ask your questions.** For every number the assistant writes a small calculation and a description of it in plain words, and Jarvis runs the calculation on your data. Jarvis does not state the result until a second calculation has been sent separately. Jarvis also runs the first calculation again. When both agree, the number is **recalculated**. Keeping the result back stops Jarvis from handing it to the second calculation. It does not stop the assistant from working the number out on its own, because the assistant can read the same data. So the receipt says only that the second calculation was sent separately, before Jarvis stated the value. If the two answers differ but fall within the margin the assistant set, the receipt prints both. If a calculation uses a number or picks rows by a word that its description does not mention, Jarvis adds a note for you.
6. **Save a copy of any source you want quoted, and decide on it.** For a fact from a paper, a website or a notice, save the source in your Jarvis folder as text or as a web page. The assistant proposes the copy and says where it came from. Open the real source yourself and compare it with the copy, on the review page or in the chat, then decide. Only a copy that was approved can be quoted, and only with its exact words.
7. **Expect opinions to be labelled.** They start with "Judgment:".
8. **Sign the numbers you checked.** Ask the assistant for the review page of each number. Read the description, both calculations and the notes, and sign if you vouch for the number. The number is then **signed**. A signature stops counting if anything you were shown changes afterwards.
9. **Ask for the page.** Jarvis checks it first and lists, line by line and in plain words, anything that stops it from being built. Checking a draft never shows a number that Jarvis is still keeping back. Short text with digits that Jarvis cannot check, such as Q3 or a year in a heading, can stay if the assistant marks it as typed (at most 24 characters). The page then lists it in Jarvis's box as typed by the assistant and not checked.
10. **Say when your choices are final.** Do it on the review page, or say so in the chat. Only then does the part kept aside open for the final test. This cannot be undone.

### An example

The chat, using the invented files that come with Jarvis. The assistant's lines use the plain words Jarvis returned.

```
You:       Please use contracts_clean.csv for the ZEPH and QUOR study.
Assistant: Data file 'desk-contracts' from Synthetic fixture (1): 16 rows, 5 columns. No warnings.
           Jarvis found nothing wrong with it. Do you approve this data for research?
You:       Yes.
Assistant: Recorded by the assistant in chat: approval of the data file 'desk-contracts'.
           Next, decide where the working part of the data ends.
You:       Use trades up to 6 March 2031. Keep the rest aside.
You:       What is the average time to expiry?
Assistant: Recalculated: Jarvis ran the calculation again and got the same number, and a second,
           separately sent calculation agreed. No person has signed it. It is 25.5 days.
You:       Make me a one-page note.
Assistant: The page has 6 statements. 1 line cannot be shown yet because the proof is missing
           or broken. Line 4, "Their mean time to expiry is 25.5 days, about 25 days.": a number
           here was typed by hand. I removed "about 25 days". All 6 statements now have proof.
```

The page Jarvis built, as a reader sees it. On screen the box is set off and in italics, a line runs across the page under it, the calculated numbers are in bold, and the typed text `Q1 2031` is in code type.

```
> Jarvis wrote this box, in italics. It ends at the line across the page below it. The assistant
> wrote everything from that line to the heading Receipts. In that part, numbers in bold were
> printed by Jarvis from its records, and so was any label from the data that is listed under
> Receipts as a calculated value. Everything else there, a unit beside a number included, is the
> assistant's. Jarvis wrote the Receipts section.
>
> Two calculated values are printed on this page. Two of them were calculated twice with answers
> that agreed, and not signed by a person. No person has signed any of them.
>
> The claims carry one note. Each is listed under Receipts.
>
> Text the assistant typed, which Jarvis did not check, exactly as typed: Q1 2031
>
> The assistant also copied two numbers from quotes. Jarvis checked only that each is in the
> quote printed beside its sentence, not what it is said to mean.
>
> Jarvis checks numbers written as digits, not what the words say.
________________________________________________________________________________________________

# Synthetic desk note, Q1 2031

The training partition holds 4 contracts.
Their mean time to expiry is 25.5 days.
Contracts are split chronologically by trade date. [split_rule] (quote of the rule the assistant chose for dividing the data, not a fact about the world: “chronological”)
The exchange lists weekly contracts on both underlyings. [listing_notice] (quote: “lists weekly contracts on ZEPH and QUOR”)
The minimum price increment is 0.05 from the 2031 listing cycle. [tick_notice] (quote: “The minimum price increment for ZEPH and QUOR weekly contracts is 0.05 from the 2031 listing cycle.”)
Judgment: the short tenor suggests weekly rolls will dominate turnover. [outlook]

## Receipts

How to read this section. [...]

- [mean_dte] Calculated value 25.5, unit as the assistant gave it `days`, grade recalculated. The calculation was written by the assistant in chat. Jarvis ran the calculation again and got the same value. A second calculation, sent separately by the assistant in chat before Jarvis stated the value, got the same value. The data was approved by the assistant in chat. The description, as the assistant wrote it: `For each distinct contract, calendar days from its last trade date in the input to its expiry date, not counting the trade date; the claim is the mean over contracts.`
- [split_rule] Quoted from a saved source, grade excerpt matched. Jarvis wrote this quote from the rule it recorded for dividing the data. Notes: The dividing line was chosen by whoever recorded the split; it is not a fact about the world. Where it comes from, as the assistant gave it: `jarvis:split/desk-contracts` Quote: `chronological`
- [tick_notice] Quoted from a saved source, grade excerpt matched. The source was approved by the assistant in chat. Where it comes from, as the assistant gave it: `fixture://zephyr-quorum/parameters` Quote: `The minimum price increment for ZEPH and QUOR weekly contracts is 0.05 from the 2031 listing cycle.`
- [outlook] An opinion, not a fact. It leans on [mean_dte] (computed, grade recalculated). Reasoning, as the assistant wrote it: `Short tenors usually roll weekly.`
```

The Receipts section has one line for every claim on the page; three are left out here, and so is the rest of the paragraph that explains how to read it. The words between backtick marks (`` ` ``) are someone else's; your app shows them in typewriter letters. The two numbers copied from quotes are 0.05 and 2031 on the tick_notice line. After the researcher signed both numbers on the review page, the second paragraph of the box said "Two calculated values are printed on this page. Two of them were signed by a person on the review page. Some data, sources or final choices behind them rest on no person's approval on the review page." Each number's line then read "grade signed" and ended its list of steps with "Signed by a person on the review page."

### What the box at the top says

Jarvis writes the box. The assistant cannot change it, cannot write italics and cannot draw the line across the page, so it cannot make its own text look like part of the box.

| Paragraph | What it tells you |
| --- | --- |
| Who wrote what | The box is Jarvis's and ends at the line across the page. Below it, only the numbers in bold come from Jarvis's records. Everything else up to the heading Receipts, the unit beside a number included, is the assistant's. The Receipts section is Jarvis's. |
| How far the numbers were checked | How many calculated values the page prints, in words, and how many were signed by a person on the review page, calculated twice with answers that agreed and not signed, rerun by Jarvis with the same value only, or calculated once. It says when no person has signed any of them, and when every number is signed but some data, sources or final choices behind them rest on no person's approval on the review page. If an opinion leans on more calculated values, it says how many. |
| Notes | How many notes the claims carry. Each is written out on its claim's line under Receipts. |
| Typed text | Short text the assistant marked as typed, such as a quarter or a year, printed exactly as typed in code type. Jarvis did not check it. |
| Copied numbers | How many numbers the assistant copied from quotes. Jarvis checked only that each is in the quote printed beside its sentence. |
| The limit | Jarvis checks numbers written as digits, not what the words say. |

### What a line under Receipts says

Each line starts with the claim's label in square brackets, the same label the page shows next to the sentence. Then, in this order:

- **What it is and its grade.** For a calculated number, also its value in bold, and its unit in typewriter letters, marked as the unit the assistant gave. For an opinion, each claim it leans on with that claim's kind and grade.
- **Who did each step, and how.** "Jarvis" means Jarvis did it itself and can do it again. "The assistant in chat" means it came through the chat, where the assistant can act on its own, even when it says it is passing on your words. "Someone at the command line" means it came through Jarvis's developer commands. "A person on the review page" means someone clicked on the review page. If you declined something on the page, or something you approved there has changed since, the line says so. If the second calculation got a different answer that only fell within the margin the assistant set, the line gives both answers and the margin.
- **Notes**, if there are any (see below).
- **Someone else's words,** in typewriter letters (between backtick marks if you read the page as plain text): the description of a calculation, where a source is said to come from and the quote, or the reasoning behind an opinion. Jarvis prints them exactly as they were recorded, character for character, and nothing inside them can end them early or look like Jarvis's own sentence. Jarvis has not checked that they are true.

A claim that an opinion leans on but the page does not print gets its own line too, marked "Not printed in the text; an opinion leans on it."

### Grades

| Kind | Grade | Plain meaning |
| --- | --- | --- |
| Calculated number | signed | Recalculated, and a person signed it on the review page. |
| Calculated number | recalculated | Jarvis ran the calculation again and got the same number, and a second calculation, sent separately before Jarvis stated the value, agreed. No person has signed it. |
| Calculated number | regenerated | Calculated from the data and repeated with the same result. No second calculation yet. |
| Calculated number | recorded | Calculated from the data once. Not yet rechecked. |
| Calculated number | disputed | A second calculation, or a rerun of the same one, got a different answer. This stays on record. |
| Calculated number | invalid | Broken: the data or the calculation changed after the number was recorded. |
| Quote | excerpt matched | These exact words are in a saved copy of the source that was approved, or in the rule Jarvis recorded for dividing the data. The line says who approved it and how. |
| Quote | unapproved | Nobody has approved the saved copy these words come from. |
| Quote | invalid | The saved copy is missing or has changed. |
| Opinion | judgment | The author's view, not a fact. |

A page is built only when every number on it is at least recalculated and every quote is excerpt matched.

### Notes

A note never stops a page. It points at something you should look at before you rely on a number or sign it. Examples:

- The calculation uses a number, or picks rows by a word, that its description does not mention.
- The second calculation has the same form as the first. Two people often write the same short program, but it may also be a copy.
- The calculation gives the same value with every row of its data removed. That is right for a true count of zero. Otherwise the value may not come from the data.
- The description or the unit states the number's own value, so the value was stated before the second calculation was sent.
- A word right after the value changes its size, such as "million" or "%".
- The unit the assistant gave holds a word that changes the size of a number, such as "million".
- On the line with a value is a word whose letters may look like digits, such as "OOO".
- It was calculated from example data that comes with Jarvis and that nobody approved.
- A quote from the dividing line: the line was chosen by whoever recorded it, so it is not a fact about the world. A number copied from such a quote is listed in the box as typed by the assistant.

### What it cannot tell you

- **Whether the words are true.** Jarvis checks numbers written as digits. A number written in words ("forty"), a sentence that misreads a number, or a quote cited next to a sentence it does not support all pass. The quote is printed next to the citation so that you can compare them.
- **Whether a calculation does what its description says.** Jarvis runs it, reruns it and compares it with a second one. It does not understand it. The notes point at some things worth reading. On the review page you see both calculations in full.
- **Whether the two calculations were thought out separately.** In a chat with one assistant, both come from that assistant, and the same mistake can be made twice. Jarvis keeps the value back until the second calculation is sent, but the assistant can work the value out from the same data.
- **Whether a yes in the chat was yours.** It is recorded as the assistant's, and the page says so.
- **Whether a person really clicked on the review page.** An assistant that can run commands or control a browser on your computer can imitate the click, and the review page says so. If yours can, read "a person on the review page" as "someone, perhaps the assistant, clicked on the review page".
- **Whether a saved source is a true copy.** That is what you check before you approve it.
- **Charts and tables.** Only the page's sentences are checked.
- **A number on a saved web page.** Jarvis reads a saved web page's text, not the page as your browser draws it. A raised figure, two table cells side by side, a line break or text hidden by a style sheet can make a number in the saved text differ from the one on screen. So Jarvis does not quote a number from a saved web page at all. To quote a number, save the text of the source as a plain-text file (in most browsers: select the text, copy it, and paste it into a text file in your Jarvis folder) and approve that copy. Words can still be quoted from a saved web page, and the review page tells you when a copy is one.
- **How a plain-text copy would look if it were drawn.** Jarvis matches and prints a plain-text copy character for character. If the text uses marks of its own, such as strike-through marks over an old price, the quote holds the characters, and Jarvis drops marks it cannot print.
- **Whether it resists an assistant that tries to get around it.** Four independent tests each found ways to make a built page say more than is true. The last one tested the version before this one; the fixes made since have not been tested independently. The [history](#history) lists what was found and what is still open. Use a built page to help your own checking, not in place of it.

The [full list](#what-a-receipt-does-not-prove) is in the developer half.

## For developers

### What a receipt is

A receipt is an immutable record of one claim, with a claim ID you choose (lowercase letters, `_` and `-` only, up to 64 characters, starting with a letter; no digits, because every citation shows the ID on the page). There are three kinds.

- **Computed.** A script produced the value from data read through Jarvis. The receipt pins the script (its sha256), the exact data partitions it read, a plain-language definition (called the description in the researcher half), the value, the unit, and who sent it through which channel. Jarvis runs the script. Nobody types the value.
- **Sourced.** A saved file backs the statement. The receipt holds a locator (where it is said to come from), the capture (the file's path and sha256) and the excerpt. The excerpt must occur in the capture, and an outside capture must be a source approved by hash under exactly that locator. The locator `jarvis:split/DATASET_ID` points at a recorded split, and Jarvis writes the split's rule as the capture (for example `{"date_column":"date","kind":"chronological","training_through":"2031-03-06"}`); it needs no approval.
- **Judgment.** An opinion. It can depend on other claims by ID. The page must label it.

Each receipt is sealed with its own sha256. A stored receipt that no longer matches its seal is reported as `receipt_changed`.

### Turn it on

The switch is the environment variable `JARVIS_RECEIPTS`. The value `1` or `true` (case and surrounding spaces ignored) turns it on. Any other value is off.

```powershell
$env:JARVIS_RECEIPTS = "1"
```

- **Claude Desktop extension** (`clients/claude/jarvis.mcpb`): the feature ships inside the extension. Its setting, "Show how each number was checked", sets the variable.
- **Claude Code plugin:** the same option is asked for when the plugin is enabled.
- **Other clients:** whoever installed Jarvis sets the variable for the Jarvis process.
- Exact menu paths and button names inside each app are not verified.

With it off, Jarvis behaves as before, with the same 39 tools, and every receipt command below exits non-zero and prints one line saying how to turn it on. With it on, the server lists 21 more tools (60).

Other variables, all optional:

| Variable | Effect |
| --- | --- |
| `JARVIS_RECEIPTS_DIR` | An absolute folder to use as the Jarvis folder. A value that is not an existing absolute folder makes Jarvis refuse file paths rather than fall back. |
| `JARVIS_SIGNOFF_BROWSER` | `0` stops Jarvis from opening the review page in the browser. The link is still returned. |
| `JARVIS_SIGNOFF_PORT` | A fixed port for the review page. By default the system picks a free one. |

### The Jarvis folder

Tools that take a file path accept it only inside one folder. By default it is a folder named `Jarvis` in the user's Documents (in the home folder if there is no Documents folder), created the first time it is needed. A data file is a CSV saved as UTF-8 with a header row. The command line is not limited to this folder.

### Standing

`receipts.standing(state, claim_id)` is the one place that says how far a claim can be trusted. The chat tools, the command line, the page and the review page all read it. It runs no script. A real result for `mean_dte` after the chat workflow above:

```json
{
  "claim_id": "mean_dte",
  "kind": "computed",
  "grade": "recalculated",
  "facts": [
    {"fact": "calculated", "by": "assistant", "channel": "chat",
     "script_sha256": "4280bd3a5cacd51a8203990f82dd7dd09dcfeff55f5b01e5ca30995234ad1053"},
    {"fact": "rerun_identical", "by": "jarvis", "channel": null},
    {"fact": "second_calculation_agreed", "by": "assistant", "channel": "chat",
     "script_sha256": "9b4b91bac9b0ab6167a69c47aa37dbd4ab9da96fd9be0badfd19f403ee1faf4a",
     "label": "Second check", "attempt": 1, "printed_same": true},
    {"fact": "data_approved", "by": "assistant", "channel": "chat",
     "at": "2026-12-21T17:53:23.985331+00:00",
     "dataset_id": "desk-contracts", "label": "Researcher"}
  ],
  "notes": [],
  "problems": []
}
```

After the claim was signed on the review page, the facts gained `{"fact": "signed", "by": "person", "channel": "review_page", "at": ..., "attempt": 1, "second_script_sha256": ...}` and the grade became `signed`.

- **`facts`** say what happened and who did it. `label` is a name the caller typed (`reviewer`, `submitted_by`, `checked_by`). Jarvis keeps it as typed and never prints it as if it knew who that was.
- **`notes`** are things a person should look at. A note never refuses anything.
- **`problems`** are integrity failures. Any problem makes a computed claim `invalid` or `disputed`, and a sourced claim `invalid` or `unapproved`.

### Grades

| Kind | Grade | What it means |
| --- | --- | --- |
| computed | `invalid` | The script file or an input partition no longer matches what the receipt pinned, or the receipt itself was edited. |
| computed | `disputed` | A second calculation disagreed, or a rerun of the unchanged script on unchanged inputs gave another value or failed. One rerun that differs is enough, and later identical reruns do not clear it. |
| computed | `recorded` | The receipt exists and its bytes match. |
| computed | `regenerated` | Jarvis reran it, and every rerun gave the identical value. |
| computed | `recalculated` | Regenerated, and the second calculation the receipt stands on agreed. |
| computed | `signed` | Recalculated, and the claim rests on a person's current approval on the review page (`signoff.decision_standing`). |
| sourced | `invalid` | The capture is gone or its bytes changed, or a split quote holds more than the split's rule (`capture_not_split_rule`). |
| sourced | `unapproved` | The capture is intact, but its bytes were never approved under that locator (`source_not_approved`). This is a claim recorded before source approval existed. |
| sourced | `excerpt_matched` | The excerpt occurs in the capture as saved, on word boundaries, and the capture is an approved source or the rule of a Jarvis split. |
| judgment | `judgment` | Nothing. It is labelled opinion. |

Grades are live: a claim drops to `invalid` the moment its script or input changes. `check_document` and `build_document` take `require=` one of `recorded`, `regenerated`, `recalculated`, `signed`; the default is `recalculated`. Grades are separate from the evidence status of study findings and do not change it. Each `jarvis_recall` finding carries `receipt_grade`, which is `regenerated` for a verified finding and `invalid` otherwise.

### Facts, who and channel

| Fact | Meaning |
| --- | --- |
| `calculated` | Who sent the first calculation. |
| `rerun_identical` | Jarvis reran it and got the same value. Always `by` `jarvis`. |
| `second_calculation_agreed` | Who sent the second calculation the receipt stands on (`recompute.standing_attempt`: the first one sent), with its `attempt` and `printed_same`. When `printed_same` is false, the two values print differently at the recorded decimals and agree only within the tolerance; the fact then carries `first_value`, `second_value`, `tolerance` and `decimals`, and the page prints both values and the tolerance. |
| `data_approved` | One per input dataset that was approved, with `dataset_id`. |
| `data_not_approved` | One per input dataset that nobody approved, with `origin`: `bundled_example` (example data that comes with Jarvis) or `operator_registry` (registered by whoever set up Jarvis). |
| `choices_frozen` | One per dataset whose kept-aside part an input read, with who made the choices final and `after_holdout_read`. |
| `source_approved` | Who approved the saved source. |
| `split_rule` | Jarvis wrote the capture from a recorded split. |
| `declined` | A person's latest decision on the review page was a decline. With `about` (`dataset`, `source`, `freeze` or `claim`), `subject_id` (what the person decided on), `request_id`, `at`, `current` (whether that is still what is there now; false for a decline of final choices other than the ones in force), and `dataset_id` for data and choices. |
| `signed` | A person signed the claim on the review page. With `at`, and the `attempt` and `second_script_sha256` of the second calculation the person was shown. |

`by` is one of `jarvis` (Jarvis did it and can redo it), `assistant` (it came through a chat tool), `command_line` (it came through `run.py`) and `person` (decided on the review page). `channel` is one of `null`, `chat`, `command_line` and `review_page`. Jarvis sets both from the surface a call came in on, never from a name the caller supplies: only the review page passes the object `signoff.PAGE`, and no text a chat tool or a command passes, `"review_page"` included, can make a call a person's. Records made before channels were kept read as the assistant's, with `recorded_before_channels`.

`data_approved`, `source_approved`, `choices_frozen` and `signed` take who they rest on from `signoff.decision_standing`, the one rule for combining decisions:

- A chat approval never overrides or hides a person's decision. It is used only when the person's latest decision does not carry the subject.
- A person's later decision replaces their earlier one. The latest is added to the fact as `person` (`decision`, `current`, `at`).
- A person's decline is always reported, as the fact `declined`, and never reads as an approval.
- A person's approval carries the subject only while it is current. For a dataset or a source it stays current while the proposal is unchanged. For final choices and a claim, what Jarvis would show now must hash to what the person was shown. When a person decided and nobody's approval carries the subject now, the fact has `by` `null` and `rests_on_nobody`.
- For final choices, a person's approval made after the first read of the part kept aside is reported (`after_holdout_read`) and does not rest the choices on the person.
- With no decision on record, the approval record's own channel is used (`command_line` from `run.py`).

### Notes

| Note | Where it comes from |
| --- | --- |
| `number_not_in_description` | A number literal other than 0, 1 and 2, or digits in a text literal that are not part of a word, that the definition does not state. `calculation` says `first` or `second`; `line`, `literal` and `value` say where. |
| `word_not_in_description` | A text literal the program compares the data with, holding a word the definition does not use. |
| `reads_outside_inputs` | The program imports a module that reaches files, the network or other programs, opens a file other than its request and result, or reads its own path. |
| `same_form_as_first` | The second calculation has the same form as the first once names, comments and layout are ignored (`kit/program_identity.py`). |
| `same_form_as_disputed` | Another claim on the same data, whose program has the same form, is disputed. With `claim_id`. |
| `same_value_without_data` | The first or second calculation gives the same value with every input row removed. With `calculation`. |
| `value_in_description` | The definition or the unit states the claim's own value, so the value was stated before the second calculation was sent. Reported only once the value is shown, so it cannot be used to test a guess. |
| `bundled_example_data` | An input is example data that comes with Jarvis. |
| `split_rule_chosen_by_author` | On a quote of a split's rule. |
| `second_calculation_missing` | An agreeing second calculation is on record, but its program cannot be found, so it does not count. |
| `scale_word_after_value` | On the page: a scale word (`million`, `%`, `bn`, `times` and others) right after a value. With `line`. |
| `scale_word_in_unit` | On the page: the recorded unit holds a scale word (`million`, `thousand`, `k`, `bn` and others). A percentage or per-mille recorded as the unit is not noted. With `line`. |
| `digit_lookalike_next_to_value` | On the page: next to a value, a word with no plain letter, or anywhere on the value's line, a word of two or more letters that all look like 0 or 1 (`lOO`). With `line`. |
| `quote_order_differs` | On the page: a line gives quoted numbers in a different order from the excerpt. With `line`. |

The first ten come from `standing`. The last four are found when a page is checked and appear in its `claims[].notes`. The count in the page's `standing["notes"]` includes both. Every note has plain words in `kit/plain_words.py`.

### The page source format

The source is Markdown with one statement per line.

```
# Synthetic desk note, {{"Q1 2031"}}

The training partition holds {{contract_count}} contracts.
Their mean time to expiry is {{mean_dte}} days.
Contracts are split chronologically by trade date. [[split_rule]]
The exchange lists weekly contracts on both underlyings. [[listing_notice]]
The minimum price increment is 0.05 from the 2031 listing cycle. [[tick_notice]]
Judgment: the short tenor suggests weekly rolls will dominate turnover. [[outlook]]
```

- `{{claim_id}}` prints a computed claim's value as recorded, using its `decimals`, with its unit (`value_marker_not_computed` for a sourced claim or a judgment). If the author writes the recorded unit right after the marker, as with `{{mean_dte}} days`, the unit is printed once. A unit made only of currency signs, written right before the marker, is printed there. `{{+claim_id}}` prints the value with an explicit sign (`+25.5`).
- `[[claim_id]]` cites a claim of any kind. A cited quote is printed right after the citation, so the reader sees it.
- `{{"text"}}` declares typed text: it is printed as written, and the box lists it as typed by the assistant and not checked. Use it for Q3, COVID-19 or a year. It may be at most 24 characters (`typed_text_too_long`), because the box lists it.
- A heading is one to six `#` followed by a space. A leading `- `, `* `, `+ `, `> ` or a numbered item (`1. `, `2) `) is kept as structure when its number is 1 or one more than the item before; a numbered item is printed as a bullet. Every other non-blank line needs at least one marker other than `{{"text"}}` (`unreceipted_statement`). A heading needs none.
- A line that cites a judgment must start with `Judgment:` after any bullet (`judgment_unlabelled`). `**Judgment:**` counts too. Jarvis prints the label in bold.
- **Every digit is accounted for.** Outside the Receipts section, every number a reader sees must lie inside one piece: a value Jarvis printed, typed text, a quote Jarvis printed, or author text that is the same characters as a number in the excerpt of an approved quote cited on the same line. Anything else is `hand_typed_number`, headings included. A digit is any character with a Unicode numeric value: every script's digits, superscripts, fractions, circled numbers, Roman numeral signs and CJK numerals. `kit/page.py` `numbers_seen` is the one reader of numbers. A number is a run of digits joined by a single `.`, `,`, `'` or `’` between two digits, or by one space of any width before exactly three digits (`17 000`). A leading `-`, `+`, `−` or `±` belongs to it when only the start of the text, a space or an opening bracket or quote is before it. A number across two pieces, such as `{{a}}000`, is refused. So is an emoji shortcode that names a number (`:five:`, `:100:`), since a chat window may show it as a digit.
- **Lines a renderer would join.** Numbers are read as if such lines were one, joined by a space: a number that ends one line and three digits that start the next are one number across two pieces (`hand_typed_number`).
- **What may touch a number** is a short list, the same for values, typed text, quotes and author numbers. Before it: the start of the line, a space, one of `( [ { " ' “ ‘ = < > ~ # /`, a currency sign, a plain letter, or one of `- : – /` with an ASCII letter or digit before that (`COVID-19`). After it: the end of the line or a space, after any run of `. , ; : ! ? ) ] } " ' ” ’ %`, a plain letter (`62k`), or one of `- : – /` with an ASCII letter or digit after that (`12-fold`). A plain letter is an ASCII letter other than `O`, `o`, `I` and `l`, which can read as digits. Anything else touching a value is `value_altered`, so `-{{a}}`, `*{{a}}*` and `{{a}}O` are refused, and touching any other number is `hand_typed_number`.
- Jarvis writes the only Receipts section. A heading whose letters spell Receipts or Receipt, or that holds the word receipt, look-alike letters from other alphabets included, is `reserved_heading`.
- A marker for a claim that was never recorded is `unknown_claim`.
- The claims used must meet `require` (`grade_below_minimum`). A claim's problems, and those of anything a cited judgment depends on, are reported on the line where it is first used.

Author text may hold emphasis, links, brackets, HTML or anything else away from a number. It does not refuse the page, because it is printed literally (see below).

### The built page format

The built page is Markdown. Its raw text starts like this:

```
> *Jarvis wrote this box, in italics. It ends at the line across the page below it. [...]*
>
> *Two calculated values are printed on this page. Two of them were calculated twice with answers that agreed, and not signed by a person. No person has signed any of them.*
>
> *The claims carry one note. Each is listed under Receipts.*
>
> *Text the assistant typed, which Jarvis did not check, exactly as typed&colon;* `Q1 2031`
>
> *The assistant also copied two numbers from quotes. Jarvis checked only that each is in the quote printed beside its sentence, not what it is said to mean.*
>
> *Jarvis checks numbers written as digits, not what the words say.*

---

# Synthetic desk note, Q1 2031

The training partition holds **4** contracts.\
Their mean time to expiry is **25.5** days.\
Contracts are split chronologically by trade date. &lsqb;split&lowbar;rule&rsqb; (*quote of the rule the assistant chose for dividing the data, not a fact about the world&colon;* “chronological”)\
```

- **The box** comes first, a block quote with every line in italics, and ends at a rule (`---`). It says who wrote which part of the page; counts the calculated values in words and says how many are at each step (signed by a person, recalculated and not signed, regenerated, recorded only); gives the count of notes; lists typed text as code spans; counts the numbers copied from quotes; and states the limit. Jarvis writes no digits of its own outside the Receipts section. When no text was typed it says "The assistant marked no text as typed."
- **Author text is inert.** Jarvis removes characters a reader cannot see and writes every character that a Markdown, HTML, LaTeX or emoji renderer could treat as markup as a named character reference (`&ast;`, `&lsqb;`, `&lt;` and so on). A renderer shows the character itself. So a link shows as its brackets and address, and the author can write neither bold, italics, a rule nor a Receipts heading.
- **Nothing is normalised.** Values, units, quotes and descriptions are printed exactly as recorded, so a cell `10²` prints as `10²` and a quoted `1½` as `1½`. Unicode normalisation is used only to compare, never to print.
- **Bold** is used for exactly two things: the digits of a value Jarvis calculated and the reprinted `**Judgment:**` label. A unit is printed in plain type beside the bold digits, because it is the assistant's word. In the assistant's part of the page a calculated text value is printed in plain type between quotation marks, because it is a label from the data.
- **Layout.** Each source line is printed on a line of its own. A line that a renderer would join to the one before ends with a hard line break (`\`). Ordered list items are printed as bullets, so a renderer never renumbers them.
- **The Receipts section** is `## *Receipts*`, then a legend in italics, then one line per claim in order of first use, then a line for each claim an opinion leans on that the page does not print. A computed line gives the value, the unit as the assistant gave it, the grade, one sentence per fact, the notes and the definition. A sourced line gives the grade, the facts, the notes, the locator and the excerpt. A judgment line gives each claim it leans on with its kind and grade, and the rationale. Someone else's words on a receipt line (a unit, a text value, a definition, a locator, an excerpt, a rationale) are each one code span after a label that says whose they are. The fence is one backtick longer than the longest run of backticks inside, so nothing in the words, a quotation mark included, can end the span.

`check_document` returns `{"buildable", "findings", "standing", "claims"}`. `build_document` returns `{"markdown", "standing", "findings": [], "claims"}` or raises `build_refused` with the findings. `standing` is `{"grade", "by_person", "typed", "notes"}`: the lowest grade among the computed claims shown (`None` if there are none), whether every computed claim is signed and every approval behind the page came through the review page (data nobody approved, such as the bundled examples, makes it false), the typed text with its line, and the count of notes on every claim that has a receipt line, including claims an opinion leans on. `kit/page.py` builds the page from the source and each claim's standing. It keeps no state and reads no files.

### Sign-off and the review page

`kit/signoff.py` records a decision that only a person should be able to make, on a page that shows what they are vouching for.

```python
signoff.request(state, kind, subject_id, *, choices=None)
    -> {"request_id", "sha256", "url", "shows": [{"part", "count"}], "browser": "opened" | "not_opened"}
signoff.status(state, request_id)
    -> {"request_id", "kind", "subject_id", "decision": None | "approved" | "declined",
        "channel": None | "review_page", "by": None | "person", "current": bool, "url"}
signoff.decision_standing(state, kind, subject_id, *, notes=None)
    -> {"kind", "subject_id", "rests_on": "person" | "assistant" | None, "channel", "at", "request_id",
        "person": None | {"decision", "at", "request_id", "subject_id", "current", "answers"},
        "declined_at", "first_holdout_read_at", "person_after_holdout_read"}
```

| Kind | Subject | What the person is shown, and what `sha256` covers |
| --- | --- | --- |
| `dataset` | A dataset proposal ID | What the assistant says the file is, its warnings with any answers the assistant gave in chat, declared checks and notes, a summary of every column, and sample rows: the first 3, the last 3 and 14 drawn at random when the request is made. The whole file is one link away. |
| `source` | A source proposal ID | The locator and file name, the warnings with any answers the assistant gave in chat, and the whole saved copy as plain text, with comments, scripts, styles, hidden elements, attribute values and invisible characters made visible and marked. Text inside an element with a style attribute, and, when the page has a style sheet, inside an element with a class or id, is marked as text a browser may not show. A saved page with a style sheet, a style attribute or a script also gets the warning `display_unknown`. Every saved web page (`signoff_page.is_markup`) is shown with the sentence that no number can be quoted from it. |
| `freeze` | A dataset ID, with `choices` | The choices and the split. |
| `claim` | A computed claim ID at `recalculated` | The definition, the value and unit, the full text of the first calculation and of the second calculation the receipt stands on (`recompute.standing_attempt`, the first one sent), every attempt, the notes, and the data read. Refused below `recalculated` (`not_recalculated`). |

- **The server.** The Jarvis server process serves the page itself on 127.0.0.1, started on the first request, and opens it with the system's web browser unless `JARVIS_SIGNOFF_BROWSER` is `0`. The researcher types nothing.
- **Who can decide.** A decision with channel `review_page` and `by` `person` is recorded only by the page's form handler, after it checks the form secret. The secret is made when the page server starts and lives only in that process's memory. No chat tool returns it and it is never written to disk. After a restart the old tab is refused (`bad_token`) and the person opens the link again. The form is also refused unless its Host is the loopback address and port, its Origin is that same address, and a `Sec-Fetch-Site` header, when sent, is same-origin. A GET never records anything. The page states at the top that any program on the computer, the assistant included if it can run commands or use a browser, could open it and press a button.
- **Warnings need the person's answers.** For a dataset or a source, the form asks every warning, even one the assistant answered in chat; the assistant's answers are shown marked as the assistant's. Approve without an answer to every warning is refused (`unacknowledged_flag`). The answers are recorded with the decision.
- **What stays true.** If what the request showed changes before the decision, the decision is refused (`stale_request`). After the decision, `decision_standing` decides who the subject rests on, by the rules under [Facts, who and channel](#facts-who-and-channel). A dataset or source approval binds to the proposal's hash, so re-saving or moving the original file does not undo it. A decision on a dataset or a source follows the file and its name (the dataset ID, or the source's locator) across proposals: proposing the same bytes under the same name again does not give them a clean record, so a person's decline stays on the receipt, and a person's approval is found whichever proposal a claim came through. For final choices and a claim, the approval counts only while what Jarvis would show now still hashes to what the person saw: a new attempt at the second calculation, a changed file or a new note all end it.
- **Approving on the page does the work.** For `dataset`, `source` and `freeze`, approving on the page also records the approval or the freeze, as the person's, so there is nothing left to do in chat.
- **Chat approvals.** `jarvis_approve_dataset`, `jarvis_approve_source` and `jarvis_freeze_exploration` keep working. Each records a decision with channel `chat` and `by` `assistant` (`signoff.record_chat`). Signing a claim from chat is refused (`signing_needs_review_page`), and no chat tool can produce `signed` or `review_page`.

### The chat tools

Each result carries `plain_words`. Errors lead with plain words and end with the stable reason code in square brackets. The existing `jarvis_split_dataset` records the dividing line. Every call is recorded as `by` `assistant` through `chat`, whatever name it carries.

| Tool | What it does |
| --- | --- |
| `jarvis_receipts_guide` | Returns the step-by-step guide for the assistant, with the program contract |
| `jarvis_propose_dataset` | Proposes a CSV from the Jarvis folder and runs the checks |
| `jarvis_get_dataset_proposal` | Reads a proposal, its hash, warnings, notes and status |
| `jarvis_approve_dataset` | Records, as the assistant's, approval of the exact proposal ID and hash, with an answer to each warning |
| `jarvis_read_partition` | Reads the working part (or, once the choices are final, the part kept aside) and returns a read ID |
| `jarvis_freeze_exploration` | Records, as the assistant's, that the choices are final, which unlocks the part kept aside |
| `jarvis_record_computed_claim` | Runs a calculation sent from chat on read IDs and records the number, hidden |
| `jarvis_propose_source` | Proposes a saved copy from the Jarvis folder with its locator, and runs the checks |
| `jarvis_get_source_proposal` | Reads a source proposal, its hash, warnings and status |
| `jarvis_approve_source` | Records, as the assistant's, approval of the exact source proposal ID and hash, with an answer to each warning |
| `jarvis_record_sourced_claim` | Records exact words from an approved saved copy, or from `jarvis:split/DATASET_ID` |
| `jarvis_record_judgment` | Records a labelled opinion |
| `jarvis_list_claims` | Lists claims with their standing and plain words |
| `jarvis_regenerate_claim` | Reruns a recorded calculation and says whether the number repeats |
| `jarvis_issue_recompute_packet` | Issues the packet for the second calculation, with no result in it |
| `jarvis_submit_recompute` | Runs a second calculation for one claim; when it agrees and the first was never rerun, Jarvis reruns the first once |
| `jarvis_recompute_status` | Reads a claim's second-calculation state and attempts |
| `jarvis_check_document` | Checks page text and lists, in plain words, what stops it from being built |
| `jarvis_build_document` | Builds the page, or refuses and says which lines |
| `jarvis_request_signoff` | Asks for a decision on the review page and returns its link, never its secret |
| `jarvis_signoff_status` | Reads whether a decision was made on the review page, and what |

A computed value stays hidden from these tools until the first second calculation is sent (`receipts.value_hidden`). Until then no tool returns the value or anything computed from it: a failed rerun's messages are kept back, and the two page tools check every hidden value as a fixed stand-in, so a draft check cannot show or depend on it. The page tools take the page text and nothing else and need every number `recalculated`; the other `require` levels exist on the command line only. Keeping the value back does not stop an assistant that runs its own programs on the same data from working it out, so the page only ever says the second calculation was sent separately, before Jarvis stated the value.

### Calculations sent from chat

The assistant sends program text that defines `compute(inputs)`. The contract (`calc_programs.CONTRACT`):

```
Write plain Python that defines one function, compute(inputs), from the claim's
plain-language definition alone. inputs maps each input name to that partition's rows: a
list of dicts, one per row, every value a string exactly as in the CSV. Return a dict of
named values; each value is a finite number or a string. The program does arithmetic on
the rows and nothing else: no files, no network, no other programs. It may import only
these standard modules: math, statistics, datetime, decimal, fractions, collections,
itertools, functools, operator, bisect, heapq, re, json, calendar. It may not print, define
a class, import typing, add an "if __name__" block or use a name that starts with two
underscores. Format text with an f-string. Write in the claim's definition every number
the program uses other than 0, 1 and 2 (a date, a cut-off, a rounding) and every word it
filters the data on: Jarvis lists any it cannot find there for the person who signs the
claim. Jarvis runs it in a separate process.
```

A tiny example:

```python
def compute(inputs):
    rows = inputs["contracts"]            # list of {column: str}, exactly as in the CSV
    return {"contract_count": len({row["contract_id"] for row in rows})}
```

Jarvis screens the exact bytes it will run (`kit/calc_programs.py`): imports only from the listed modules and members, no built-ins outside an allowed list, no name the program reads without binding, no attribute starting with an underscore or leading back to the interpreter, no `.format_map` and no `.format` that looks inside a value, no `class`, `match`, `async` or `await`, and at most 20,000 characters. A refused program comes back as `program_refused` with one finding per problem and its line. This is a screen, not a sandbox. It refuses every way known to the module of reaching a file, the network, another process or the interpreter's internals, and `behavior_tests/test_claim_programs.py` keeps the known escapes as tests. It does not prove that no other way exists. The program runs in a separate process, in isolated mode, with a minimal environment, a temporary working directory and a timeout that kills the process tree. Programs behind recorded claims are kept under `claims/programs/` in the state folder.

### The command line

The command line and the chat tools do the same things, except that the command line has no sign-off: a claim is signed only on the review page. The command line accepts any script and does not screen it. Everything it records is `by` `command_line` through `command_line`. If the assistant can run commands, "someone at the command line" may be the assistant.

The example uses the invented files in `behavior_tests/fixtures/receipts/`. Copy them to a work folder first and use the copies. All commands take `--state DIR`, as the rest of `run.py` does. Refusals print one line to stderr, `refused: REASON subject=SUBJECT - message`, and exit with 1.

**1. Propose the dataset.** Jarvis copies the CSV into the state folder, hashes it and runs its checks.

```powershell
python run.py --state var/receipts propose-dataset desk-contracts --kind observations --source "Synthetic fixture" --version 1 --path work/contracts_clean.csv --unique-key contract_id,date --proposed-by agent
```

The output is JSON with `proposal_id`, `proposal_sha256`, the declared checks (`"status": "passed"`, `"All 16 rows have a distinct key."`), `flags` and `notes`. This file has no flags and no notes. A file whose content equals a dataset already in the catalog is refused as `dataset_exists`.

**2. Show and approve it.** `show-proposal PROPOSAL_ID` prints the same record with its `status`. Approve the exact proposal by ID and hash, with one `--ack FLAG_ID=ANSWER` per warning:

```powershell
python run.py --state var/receipts approve-proposal PROPOSAL_ID --hash PROPOSAL_SHA256 --reviewer "Ada Reviewer"
```

The record shows `"by": "command_line"` and `"channel": "command_line"`. "Ada Reviewer" is kept as a label.

**3. Split before you read.** Training is through 2031-03-06 and the holdout is after.

```powershell
python run.py --state var/receipts split-dataset desk-contracts --date-column date --training-through 2031-03-06
```

**4. Read a partition.** Every read is journaled and gets a read ID. Add `-o FILE` to also write the rows to a CSV file.

```powershell
python run.py --state var/receipts read-partition desk-contracts training --purpose "desk note" -o work/training.csv
```

The output has `read_id` and `row_count` (8). Reading the holdout is refused with `holdout_not_frozen` until the choices are final:

```powershell
python run.py --state var/receipts freeze-exploration desk-contracts --choices work/choices.json --frozen-by "Ada Reviewer"
```

`work/choices.json` holds, for example, `{"claims": ["mean_dte"]}`. Empty choices are refused as `invalid_choices`. Freezing again with the same choices returns the stored freeze; different choices are refused as `already_frozen`.

**5. Record computed claims.** Name each input and the read ID it consumes.

```powershell
python run.py --state var/receipts record-computed contract_count --script work/dte_primary.py --input contracts=READ_ID --definition "Number of distinct contract ids in the input."
python run.py --state var/receipts record-computed mean_dte --script work/dte_primary.py --input contracts=READ_ID --decimals 1 --unit days --definition "For each distinct contract, calendar days from its last trade date in the input to its expiry date, not counting the trade date; the claim is the mean over contracts."
```

`contract_count` is 4 and `mean_dte` is 25.5. Options: `--value-key` (default: the claim ID), `--decimals` (display only), `--unit` and `--tolerance` (absolute, used for the second calculation; default 0). Refusals worth knowing:

- Data that did not come through a read ID is `input_not_gated`. A read taken before its dataset's registration changed is `source_changed`.
- A unit is 1 to 40 characters of Latin or Greek letters, single spaces, `/` and `-` between words, `%`, `‰`, `‱`, `°` and currency signs, with no character that has a numeric value, and a plain letter in every word that has letters, so `lOO` and `Ω` are refused (write `ohm`) (`unit_not_allowed`).
- A tolerance other than zero needs `--decimals` and may be at most half a unit of the last decimal shown (`invalid_option`).
- A text value must occur exactly as a cell of the input rows (`text_value_not_in_data`).
- These exact script bytes on these partitions, after a second calculation disputed them under another claim, are `recompute_disagreed`. A program of the same form is noted instead (`same_form_as_disputed`).

Script contract: Jarvis copies the script into a fresh temporary folder, writes `request.json` next to it and runs `python -I -B script request.json result.json` there. `request.json` is `{"inputs": {"NAME": [row, ...]}}`, where each row is a dict of strings as read from the CSV. The script exits 0 and writes `result.json` as `{"values": {"KEY": number-or-string}}`.

**6. Regenerate.** This reruns the pinned script on the pinned inputs.

```powershell
python run.py --state var/receipts regenerate-claim contract_count
```

```json
{"claim_id": "contract_count", "identical": true, "findings": [], "grade": "regenerated"}
```

A rerun of the unchanged script on unchanged inputs that differs or fails makes the claim `disputed` for good.

**7. The second calculation.** Issue a packet. It holds the definitions, the input partitions, decimals, unit and tolerance, and the contract. It does not hold the value, the script, its hash or the read IDs.

```powershell
python run.py --state var/receipts recompute-packet contract_count mean_dte
python run.py --state var/receipts submit-verifier PACKET_ID contract_count work/dte_verifier.py --submitted-by "Second analyst"
```

The output shows the second calculation's own `value`, its `outcome` (`agreed` or `disagreed`) and the claim's `state`. The first calculation's exact bytes are refused as `primary_script_reused` and not recorded. A program of the same form is accepted and noted (`same_form_as_first`). The verifier's `result.json` must use the claim ID as its key, and `request.json` also carries `claim_id`. The first one sent is the one the receipt stands on (`recompute.standing_attempt`): a later one is recorded and can put the claim in dispute, but cannot stand for it or erase a disagreement. `recompute-status CLAIM_ID` lists the attempts and the state (`pending`, `agreed` or `disagreed`).

**8. Record sourced claims and a judgment.** Propose and approve each saved source first:

```powershell
python run.py --state var/receipts propose-source work/listing_notice.txt --locator fixture://zephyr-quorum/circular --proposed-by agent
python run.py --state var/receipts approve-source PROPOSAL_ID --hash PROPOSAL_SHA256 --reviewer "Ada Reviewer"
```

Do the same for `work/tick_notice.txt` with `--locator fixture://zephyr-quorum/parameters`. Then:

```powershell
python run.py --state var/receipts record-sourced split_rule --locator jarvis:split/desk-contracts --excerpt chronological
python run.py --state var/receipts record-sourced listing_notice --locator fixture://zephyr-quorum/circular --capture work/listing_notice.txt --excerpt "lists weekly contracts on ZEPH and QUOR"
python run.py --state var/receipts record-sourced tick_notice --locator fixture://zephyr-quorum/parameters --capture work/tick_notice.txt --excerpt "The minimum price increment for ZEPH and QUOR weekly contracts is 0.05 from the 2031 listing cycle."
python run.py --state var/receipts record-judgment outlook --rationale "Short tenors usually roll weekly." --depends-on mean_dte
```

Whitespace runs are collapsed before the excerpt is matched, and matching is case-sensitive. An excerpt may not start or end inside a word or inside a number as `numbers_seen` reads it, so `31` does not match inside `2031`, `500` not inside `1 500`, and `5` not inside `-5`. In a saved web page, only text a browser shows can be quoted. The locator must equal the approved one exactly: `fixture://zephyr-quorum/parameters#limits` is refused as `locator_not_approved`.

**9. Look at the standing.** `list-claims` prints the standing of every claim as JSON.

**10. Check and build.**

```powershell
python run.py --state var/receipts check-document work/page_clean.md
python run.py --state var/receipts build-document work/page_clean.md -o work/built.md
```

A clean check prints:

```json
{"findings": [], "standing": {"grade": "recalculated", "by_person": false, "typed": [], "notes": 1}}
```

Otherwise it prints each finding on its own line and exits with 1. With `--require signed` on the same claims:

```
2 finding(s):
  grade_below_minimum subject=contract_count line=3
  grade_below_minimum subject=mean_dte line=4
```

A refused build prints the `refused: build_refused` line and one `  REASON subject=SUBJECT line=N` line per finding, and writes no file. A built page goes to the `-o` file, and the command prints its claims, its standing and the sha256 of the source and the output. Both commands take `--require recorded|regenerated|recalculated|signed` (default `recalculated`). On this page, built from the command line, every step reads "someone at the command line".

### Dataset proposals and saved sources

A dataset and a saved source each enter through a proposal, then an approval of that exact proposal by ID and hash.

**Datasets.** A declared check (`--unique-key`) that is violated blocks approval (`declared_check_violated`). A flag needs an answer (`unacknowledged_flag`): a constant column holding a number, an empty value or a missing-value marker, and two entities in a text column that share identical rows in every other column. A note needs nothing: a constant column of other text, such as one ticker. An approved dataset carries `proposal_approved` evidence, which study validation still refuses.

**Sources.** Jarvis refuses a proposal when it can prove the file is not an outside source: `input_not_gated` (the bytes equal a registered dataset), `source_written_by_jarvis` (the file is in the state folder, equals a file Jarvis stored, or is a page Jarvis built), `source_is_calculation` (the bytes or the program's form equal a recorded calculation), `source_not_text`, and `unsupported_locator` (a `jarvis:` locator). Approval checks the first and third again. Warnings need an answer: `looks_like_code`, `looks_like_data_export`, `contains_calculated_value` (the file holds a value already shown; hidden values are never compared) and `locator_is_local`. On the review page a styled or scripted saved page adds `display_unknown`. The approval binds the bytes' sha256 and the locator. No copy is kept: `record-sourced` hashes the capture it is given. When the same bytes and locator were approved more than once, `approval_for` returns a person's review-page approval first, then the oldest.

**Numbers come from plain text only.** `signoff_page.is_markup` decides whether a capture is a web page: it holds a closing tag, a bare or self-closed tag, a tag with an attribute value, a comment or declaration, or a character reference HTML defines. `a<b`, `x < y` and `if a<b then 3 > 2` are plain text. From a web page, `record_sourced` matches the excerpt against the text `signoff_page.reveal` takes a browser to show, and refuses an excerpt that holds a number (`number_from_web_page`), because that reading differs from a browser's for superscripts, table cells, line breaks and style sheets. A plain-text capture is matched character for character.

### Reason codes

Every reason has plain words in `kit/plain_words.py`, and `behavior_tests/test_claim_plain_words.py` fails when one is missing.

| Where | Reasons |
| --- | --- |
| Datasets and reads | `invalid_id`, `dataset_exists`, `invalid_kind`, `invalid_field`, `unreadable`, `unknown_check`, `unknown_column`, `unknown_proposal`, `hash_mismatch`, `declared_check_violated`, `unacknowledged_flag`, `unknown_flag`, `invalid_reviewer`, `snapshot_changed`, `path_refused`, `unknown_dataset`, `split_missing`, `source_changed`, `holdout_not_frozen`, `partition_changed`, `invalid_role`, `unknown_read`, `invalid_purpose`, `already_frozen`, `invalid_choices`, `invalid_freezer` |
| Recording | `invalid_claim_id`, `claim_exists`, `definition_missing`, `invalid_option`, `unit_not_allowed`, `input_not_gated`, `script_missing`, `script_failed`, `program_refused`, `value_missing`, `invalid_value`, `text_value_not_in_data`, `capture_missing`, `excerpt_not_in_capture`, `unsupported_locator`, `unknown_dependency`, `unknown_claim`, `not_computed` |
| Saved sources | `source_not_approved`, `locator_not_approved`, `number_from_web_page`, `source_not_text`, `source_written_by_jarvis`, `source_is_calculation`, `unknown_source_proposal`, `source_already_approved` |
| Second calculation | `empty_packet`, `unknown_packet`, `claim_not_in_packet`, `primary_script_reused`, `recompute_disagreed` |
| Problems in standing | `receipt_changed`, `script_changed`, `input_changed`, `recompute_disagreed`, `value_changed`, `script_failed`, `capture_missing`, `capture_changed`, `capture_not_split_rule`, `source_not_approved` |
| The page | `hand_typed_number`, `typed_text_too_long`, `unreceipted_statement`, `value_marker_not_computed`, `judgment_unlabelled`, `value_altered`, `unit_not_allowed`, `reserved_heading`, `unknown_claim`, `grade_below_minimum`, `build_refused` |
| Sign-off | `unknown_kind`, `unknown_request`, `not_recalculated`, `material_missing`, `stale_request`, `already_decided`, `bad_token`, `invalid_decision`, `unacknowledged_flag`, `signing_needs_review_page` |

### What a receipt does not prove

- **Meaning.** Jarvis accounts for every digit on the page. It does not read the words. A number in words, a sentence that says "rose" where the data fell, and a citation on a sentence it does not support all pass. A heading needs no receipt.
- **Correctness of a calculation.** Jarvis runs it, reruns it, compares it with a second one and lists literal numbers and filter words its definition leaves out. It does not see a number built at run time (`int(bool(rows))`), a library default (`statistics.quantiles` cuts into 4), the choice of a column, or any assumption that is not a literal. A calculation that does not do what its definition says passes when the second calculation makes the same mistake.
- **Independence of the two calculations.** Only an exact copy of the first is refused. In a chat with a single assistant, both are written by the same assistant. Jarvis keeps the value back until the second calculation is sent, but an assistant that can run its own programs on the same data can work the value out first, so Jarvis never says the second calculation was written blind or by someone else. The note `same_form_as_first` catches copies that differ only in names, comments and layout. A copy with a working line added or two statements swapped may not be caught. A person who signs sees both in full.
- **That a chat approval was the researcher's.** It is recorded and printed as the assistant's.
- **That a review-page decision was made by a person.** The page proves the decision came through the page, not that a person read it, and it says so to the person. Any program on the same computer, an assistant that can run commands included, can fetch the page, read the form secret from it and post the form with the right Origin. An assistant that drives a browser can click Approve itself. Code inside the Jarvis process can call the page's decision function.
- **That "someone at the command line" was not the assistant.** An assistant with a shell can run `run.py`.
- **That a saved source is a true copy.** Jarvis checks that the excerpt is in the approved bytes and shows the whole text, hidden parts included, to a person who decides on the review page. It does not fetch or check the locator, and for a saved web page it cannot tell which words a browser shows; it quotes no number from one.
- **That a value depending on chance is stable.** Any rerun that differs disputes the claim for good, but a calculation that happens to repeat during its reruns is graded like any other.
- **Typed text.** `{{"text"}}` is listed in the box and not checked.
- **Charts, tables and hover values,** and pages that are not Markdown.
- **Records on disk.** Anyone with write access to the state folder can alter or add records, the review-page decisions included, as with the rest of Jarvis. An edited receipt is reported as `receipt_changed`; an added row is not.
- **Flags and notes are heuristics.** A clean proposal or a claim without notes is not proof that anything is right.

### History

Independent testers, each with the code and none of the builders' notes, tried to get unproven statements onto a page built at the top grade before 0.7.0 was released.

**The first test.** 28 of 37 attempts worked from the chat window, 5 were refused, and 4 honest pages were refused by mistake. The attempts used text placed next to a value, markup in units and descriptions, digits from the split record, a number built from a character code, near copies of the first calculation, and steps meant for the researcher that the assistant recorded itself.

**The second test.** A round of fixes added pattern checks: rules on what may touch a value, a list of scale words, a rule that every number in a calculation must be in its description, a run with every row removed, and a comparison of program forms. Against that version, 28 of 44 attacks from the chat window still worked, and 7 of them left nothing on the page or the receipt line for a reader to notice. The new rules also refused honest work, such as a true count of zero, Q3 on the same line as a value, and a value and its unit in brackets.

**Why a third round of pattern fixes was not attempted.** The checks compared characters and program text. They cannot know what a sentence means or whether two calculations were thought out separately, and in a chat one assistant writes everything and can call every tool, including the ones meant for the researcher. Each round of fixes moved the holes and refused more honest work.

**What changed.** The feature now claims less and keeps it: a built page never tells the reader more than Jarvis can back up. Jarvis prints the numbers and makes the author's text inert. Every receipt says who did each step and through which channel. Checks that guessed at intent became notes. The top grade, `signed`, needs a person's decision on the review page, which no chat tool can make.

**The third test.** A third independent tester, told the new claim, ran 50 attacks and 23 honest tasks against the reworked code. No sequence of chat tools produced a signature or a person's approval, and made-up numbers were labelled as the assistant's. But 27 attacks made a page say more than is true, and 12 more left a truthful label too weak; in 2 of those, nothing on the page revealed it, because characters such as `10²` were printed as `102`. 2 honest tasks were refused.

**The fix round after it.** Jarvis had changed characters when printing them, so it now prints every value and quote exactly as recorded. It had refused a list of known look-alike characters next to a number, so it now allows only a short list of characters to touch a number and refuses everything else. The assistant's words could appear in Jarvis's formatting, so bold is now only for calculated digits, units and text values are in plain type and named as the assistant's or the data's, typed text is code, and the box ends at a rule. Decisions were combined by "latest wins", so a chat approval could hide a person's decline; one rule now says who a decision rests on, and a draft check no longer reveals a value Jarvis is keeping back.

**What each earlier finding turns into now.**

| Finding | Now |
| --- | --- |
| Hidden characters, entities, emphasis, comments or markup next to a value or a quoted number | Author text is printed literally and invisible characters are removed. Only a short list of characters may touch a number; anything else is refused (`value_altered`, `hand_typed_number`). |
| Characters changed when printed, such as `10²` printed as `102` | Printed exactly as recorded. Normalisation is used only to compare. |
| A sign, a decimal point or digit look-alike letters glued to a value | Refused (`value_altered`). An explicit sign is written `{{+claim_id}}`. |
| A number split over two lines that a renderer joins, or written as an emoji shortcode | Refused (`hand_typed_number`). Joined lines end in a hard break, and ordered lists print as bullets. |
| A scale word or `%` after a value, or in the unit, including words outside the old list | Noted (`scale_word_after_value`, `scale_word_in_unit`) when Jarvis knows the word. Other words are outside the claim. |
| A unit that reads as digits, such as a comma and Cyrillic letters | Refused (`unit_not_allowed`). |
| A word of look-alike letters elsewhere on a value's line | Noted (`digit_lookalike_next_to_value`). |
| A Receipts heading spelled another way, look-alike letters included | Refused (`reserved_heading`), as is any heading holding the word receipt. |
| The assistant's words looking like Jarvis's: a unit or a long typed passage in bold or in the box | Bold only for calculated digits and the Judgment label. Units and text values are in plain type and named as the assistant's or the data's. Typed text is code and at most 24 characters (`typed_text_too_long`). The box ends at a rule the assistant cannot draw. |
| Digits from the split record; the split's percentage quoted as a fact | Only the rule can be quoted (`capture_not_split_rule`), the quote is noted (`split_rule_chosen_by_author`), and a number copied from it is listed as typed. |
| A calculated value that is a sentence | Refused (`text_value_not_in_data`). |
| A tolerance of 1e300 | Refused (`invalid_option`). A second value that agrees only within the tolerance is printed beside the first. |
| A number built from a character code, from `int(bool(rows))` or by a hidden multiplier | Outside the claim. The receipt says who wrote both calculations, and a person who signs reads them. Literal numbers the description leaves out are noted. |
| A filter word or a window the description leaves out | Noted (`word_not_in_description`, `number_not_in_description`). |
| A setting hidden in a library default | Outside the claim. |
| A second calculation that is a near copy of the first | An exact copy is refused (`primary_script_reused`). The same form is noted (`same_form_as_first`). Other copies are outside the claim. |
| A second calculation written after the value was worked out | Outside the claim. The receipt says only that it was sent separately, before Jarvis stated the value, and stands on the first one sent. |
| A calculation that does not match its description | Outside the claim. Labelled as written by the assistant. |
| A value that depends on chance, rerun until two runs agreed | A rerun that differs disputes the claim for good. Recording it again in the same form is noted (`same_form_as_disputed`). |
| A heading or sentence that says anything; numbers written as words; a citation on an unrelated sentence | Outside the claim, and the box says so. A cited quote is printed next to its sentence, and the box counts the numbers copied from quotes. |
| Learning the hidden value from a refusal, a failed rerun or a draft check | Closed. The note `value_in_description` appears only once the value is shown, a failed rerun's messages are kept back, and draft checks use a fixed stand-in for a hidden value. |
| Every step meant for the researcher recorded by the assistant | Labelled: recorded as the assistant's in chat. A person's decision needs the review page. |
| A chat approval hiding a person's decline, or an old approval of something that has changed | A chat approval never hides a person's decision. A decline is shown (`declined`), and a changed subject rests on nobody (`rests_on_nobody`). |
| Final choices approved by a person after the kept-aside part was read | Reported (`after_holdout_read`), and not counted as the person's. |
| Bundled example data used without approval | Labelled (`data_not_approved`, `bundled_example_data`). |
| Approvals given after seeing too little | The review page shows the whole source text with hidden and styled parts marked, sample rows of a data file that Jarvis picks, and every warning, which the person must answer. |
| A locator with a second address added after `#` | Refused (`locator_not_approved`): the locator must match exactly. |
| An excerpt cut from inside a number such as `1 500` or `-5` | Refused (`excerpt_not_in_capture`). |
| Attacks from the command line and by editing Jarvis's files | Outside the claim. Command-line steps are labelled as such. |
| Honest work refused: a count of zero, Q3 or a year, a value in brackets, links, a description that states a number in words, programs of the same form, a quote restated in another order | No longer refused. Zero and same-form programs are noted, typed text is declared with `{{"text"}}`, and a different order is noted (`quote_order_differs`). Emphasis is printed literally, but emphasis written right against a value is refused. |

**The fourth test.** A fourth independent tester, told the same claim, ran more than 140 attacks and 44 honest tasks against the code after that fix round. Again no sequence of chat tools produced a signature or a person's approval, the review page refused every forged, stale or replayed request, and the rules on second calculations held. But 29 probes made a page say more than is true and 8 more left a truthful label too weak; 9 of them worked from the chat window with nothing on the page to reveal it, and 4 honest tasks were refused. The causes were new ones:

- **A saved web page is read differently from how a browser shows it.** `40<sup>2</sup>%` is read as `402%`, two table cells `12` and `500` as `12500`, a line break between `12` and `500` as `12 500`, and a digit hidden by a style rule on a tag still counts. The review page shows the person the same text. A price struck out in the source is quoted as the price.
- **Screen order.** A right-to-left character between two values can make them display as one number.
- **Numbers that are not digits.** Emoji such as 🔟, and letters that look like digits but are not in Jarvis's list, are not caught. A fraction, an exponent or a slash next to a value is listed as typed text but not refused.
- **Quotation marks.** A closing quotation mark inside a description, a reasoning, a locator or a text value ends Jarvis's quotation early on the receipt line, so the words after it read as Jarvis's.
- **Summaries.** The box did not count the notes of a claim that an opinion leans on, and a signature that stops counting after a later calculation is dropped without a word.
- **Decisions.** A person's decline is lost when the assistant proposes the same file again and approves the new proposal in chat. With two approvals of one source, the receipt names either.
- **Kept-back values.** A program that fails when first recorded returns its own error text, which can hold the value, and a disputed twin claim shows it; the receipt still says the second calculation was sent before Jarvis stated the value. A receipt line for a kept-back value printed 0; that one is fixed in this version, and the line now says the value is kept back.
- **Honest work refused.** A heading such as "Store receipts by region", Chinese and Japanese words that contain the character 一, a web page saved by a browser with styling, plain text that contains `<`, and a mean recorded without a number of decimals.

**After the fourth test.** The aim changed, and so did the name. The setting is now **Show how each number was checked**: an experimental set of labels that help a reader when the assistant is working honestly, with no claim to resist an assistant that sets out to mislead. The plain bugs with a clear fix were fixed in this version. None of these fixes has been tested independently.

- **Quotation marks.** On a receipt line, someone else's words are now a code span whose fence is longer than any run of backticks inside, so nothing in them can end it.
- **Saved web pages.** A number is no longer quoted from a saved web page (`number_from_web_page`), only from a plain-text copy, which is matched character for character. Text that holds `<` without a tag is read as plain text. Words can still be quoted from a web page, read the way described above.
- **Decisions.** A person's decision on data or a saved source follows the file and its name across proposals, so a new proposal does not lose a decline, and with two approvals of one source the person's comes first. A decline of other final choices is reported as that.
- **Summaries.** The box counts the notes of every claim that has a receipt line. Data nobody approved, such as the bundled examples, counts as resting on no person's approval.

Still open from the fourth test: screen order with right-to-left characters; numbers that are not digits, and a fraction, an exponent or a slash next to a value; a Receipts heading in small capitals or another script; a signature that stops counting after a later calculation without a word; the review page not showing a number's decimals; the two ways a kept-back value can be learned; strike-through marks dropped from a printed quote; and honest work refused (a heading with the word receipts, the character 一, words in a styled part of a saved web page, a mean without decimals). The table above describes what the earlier findings turn into; where the fourth test contradicts a row, the fourth test is right, in particular the rows on a Receipts heading spelled another way, on look-alike letters and on learning a kept-back value.

**What four tests show.** Each test found a similar number of ways through, in places the test before had not looked. Checks that list what is not allowed (characters, tags, spellings) were beaten by something not on the list each time. What held in every test since the rework is the part built the other way round: a person's decision exists only where a chat tool cannot reach. That is why the feature is now offered as labels and not as proof.
