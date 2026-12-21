# Claim receipts

## For researchers

**What it does.** Jarvis can refuse to show a number it cannot prove. With this feature on, every number and every factual sentence on a page you ask for comes with proof. A number is proven when it was calculated from your approved data and a second, separately written calculation got the same answer. A fact is proven when its exact words are in a copy of the source that you saved and approved. If any sentence lacks proof, Jarvis lists it and does not build the page.

You do not type commands. You talk to the assistant in the chat window, and it does every step through Jarvis. You make the decisions.

### Turn it on

The feature is off by default. It is one setting, titled **Proof for every number**.

- **Claude Desktop:** the Jarvis extension's settings have a switch with that title.
- **Claude Code:** the app asks for the same option when the plugin is enabled, and lists it with the plugin's options afterwards.

After you change the setting, restart the app so that Jarvis restarts. Where each setting sits inside each app has not been verified, so look for the title. Other apps (Cursor, ChatGPT, a terminal) need whoever installed Jarvis to switch it on. See the developer half below.

### Your Jarvis folder

Jarvis reads your files from one folder only: a folder named `Jarvis` in your Documents. Jarvis creates it the first time it is needed. Put your data files and saved copies of sources there. A data file is a table saved from your spreadsheet program as "CSV UTF-8", with the column names in the first row. Files anywhere else are refused.

### What you do

To start, say something like: "Jarvis, I want proof for every number. Use the file sales.csv in my Jarvis folder."

1. **Put the data file in your Jarvis folder** and ask the assistant to use it.
2. **Read what Jarvis found.** The assistant reports a headline (rows and columns), any warnings, any notes and anything that blocks. A warning might say that a column holds the same value on every row, or that two names have identical rows and may be the same thing listed twice. Notes need no decision. A block means the file must be fixed first.
3. **Answer each warning in your own words, then say yes or no.** Only an explicit yes counts as approval. Asking the assistant to look at or analyse a file is not approval. Your answers are recorded with it.
4. **Say where the working part of the data ends.** Give a date or a share of users. Jarvis keeps the rest aside, locked, for one fair final test.
5. **Ask your questions.** For every number the assistant writes a small calculation and Jarvis runs it on your approved data. A second calculation, written separately, must get the same answer before the number counts as proven. Every setting inside a calculation, such as a cut-off, a time window or a start date, must be written in its description, which you can read on the page. If the assistant asks to add one, say whether you agree with it.
6. **Save a copy of any source you want quoted, and approve it.** For a fact from a paper, website or notice, save the source in your Jarvis folder as text or HTML. The assistant proposes the copy and says where it came from. Jarvis tells you what it found, and any warnings. Open the real source yourself, compare it with the copy, answer each warning, then say yes or no. Only a copy you approved can be quoted. The assistant then quotes exact words, and Jarvis checks that they are in your copy. Nothing is quoted from memory, and a file the assistant wrote itself is not a source.
7. **Expect opinions to be labelled.** They start with "Judgment:".
8. **Ask for the page.** The assistant asks Jarvis to check it. Jarvis lists, line by line and in plain words, every sentence that has no proof. The page is built only when that list is empty. It ends with a Receipts section that starts with one sentence on how to read it.
9. **Say when your choices are final.** Only then does the assistant record that, and the part kept aside opens for the final test. This cannot be undone.

### An example

```
You:       Please use contracts_clean.csv for the ZEPH and QUOR study.
Assistant: Data file 'contracts_clean': 16 rows, 5 columns. No warnings.
           Jarvis found nothing wrong with it. Do you approve this data for research?
You:       Yes.
Assistant: Approved. Where does the working part of the data end?
You:       Use trades up to 6 March 2031. Keep the rest aside.
You:       What is the average time to expiry?
Assistant: 25.5 days. It was calculated twice, by two separately written calculations, and they agree.
You:       Make me a one-page note.
Assistant: One sentence cannot be shown: a number in it was typed by hand.
           I replaced it with a calculated number, and Jarvis now says all statements have proof.
```

### What the words on the page mean

| Kind | Grade | Plain meaning |
| --- | --- | --- |
| computed | confirmed | Proven: calculated from your data, and a second, separately written calculation got the same answer. |
| computed | regenerated | Calculated from your data and repeated with the same result. No second, independent check yet. |
| computed | recorded | Calculated from your data once. Not yet rechecked. |
| computed | disputed | In dispute: a second calculation got a different answer. |
| computed | invalid | Broken: the data or the calculation changed after the number was recorded. |
| sourced | excerpt_matched | Quoted: these exact words are in a saved source document that you approved, or in the rule Jarvis recorded for dividing your data. The receipt line says which. |
| sourced | unapproved | Not usable yet: nobody has approved the saved source document these words come from. |
| sourced | invalid | Broken: the saved source document is missing or has changed. |
| judgment | judgment | Opinion: the author's view, not a fact. |

### What it cannot tell you

- It catches honest mistakes. It does not stop an assistant that sets out to get a false number onto a page. Two independent tests of 0.7.0 did that from the chat window without any approval from the researcher. The ways the first test found that needed no approval are now refused. A second test, run after those fixes, found new ones, and they are still open. See [what the first test found](#what-an-independent-test-found) and [what the second found](#what-a-second-independent-test-found).
- It does not check that a sentence means what its proof supports, only that the proof exists.
- It does not check that a saved source is a true copy of the original. That is what you check before you approve it. Jarvis refuses files it can prove are not outside sources and warns about files that look like program code or data exports, but it cannot tell a forged document from a real one.
- In a chat with one assistant, both calculations come from the same assistant. A mistake in reasoning can be made twice.
- A setting in a calculation has to be written in its description, but Jarvis does not check that the setting is sensible or where it came from. Read the descriptions.
- Charts, tables and hover values are not checked. Only sentences are.
- A chat approval, of a data file or of a saved source, is recorded when the assistant records it. It is told to wait for your yes. Nothing technical stops it from recording one you did not give.

The [full list](#what-a-receipt-does-not-prove) is in the developer half.

## For developers

### What a receipt is

A receipt is an immutable record of one claim, with a claim ID you choose (lowercase letters, `_` and `-` only, up to 64 characters, starting with a letter; no digits, because every citation shows the ID on the page). There are three kinds.

- **Computed.** A script produced the value from registered data. The receipt pins the script (its sha256), the exact data partitions it read, a plain-language definition and the value. Jarvis runs the script. You never type the value.
- **Sourced.** A saved file backs the statement. The receipt holds a locator (where it came from), the capture (the file's path and sha256) and the excerpt you rely on. The excerpt must occur in the capture. Any outside capture must be a source the researcher approved by hash, under the same locator (see [Saved sources](#saved-sources-refusals-and-warnings)). The locator `jarvis:split/DATASET_ID` points at a recorded split, and Jarvis writes that split's rule as the capture (for example `{"date_column":"date","kind":"chronological","training_through":"2031-03-06"}`); it needs no approval. Hashes, counts and the text typed into the dataset's proposal are not part of it and cannot be quoted.
- **Judgment.** Your opinion. It can depend on other claims by ID. The document must label it.

### Turn it on

The switch is the environment variable `JARVIS_RECEIPTS`. The value `1` or `true` turns it on. Any other value is off.

```powershell
$env:JARVIS_RECEIPTS = "1"
```

- **Claude Desktop extension** (`clients/claude/jarvis.mcpb`): the feature ships inside the extension. Its setting, "Proof for every number", sets the variable.
- **Claude Code plugin:** the same option is asked for when the plugin is enabled.
- **Other clients:** whoever installed Jarvis sets the variable for the Jarvis process.
- Exact menu paths and button names inside each app are not verified.

With it off, Jarvis behaves as before, with the same 39 tools, and every command-line command below exits non-zero and prints one line saying how to turn it on. With it on there are 19 more tools (58). The dataset commands also see approved proposals, so `split-dataset` works on them.

All commands take `--state DIR`, as the rest of `run.py` does. The examples use `--state var/receipts`.

### The Jarvis folder

Tools that take a file path accept it only inside one folder. By default it is a folder named `Jarvis` in the user's Documents (in the home folder if there is no Documents folder), created the first time it is needed. Set `JARVIS_RECEIPTS_DIR` to an absolute folder to use another one. If that variable is set to something that is not an existing absolute folder, Jarvis refuses file paths rather than falling back. A data file is a CSV saved as UTF-8 with a header row.

### The chat tools

Each result carries `plain_words`. Errors lead with plain words and end with the stable reason code in square brackets. The existing `jarvis_split_dataset` records the dividing line.

| Tool | What it does | Who decides |
| --- | --- | --- |
| `jarvis_receipts_guide` | Returns the step-by-step guide for the assistant, with the program contract | Assistant |
| `jarvis_propose_dataset` | Proposes a CSV from the Jarvis folder; runs the checks | Assistant |
| `jarvis_get_dataset_proposal` | Reads a proposal, its hash, flags, notes and status | Assistant |
| `jarvis_approve_dataset` | Records approval of the exact proposal ID and hash, with the researcher's answer to each warning | Researcher's explicit yes |
| `jarvis_read_partition` | Reads the working part (or, once frozen, the part kept aside) and returns a read ID | Assistant |
| `jarvis_freeze_exploration` | Makes the choices final and unlocks the holdout | Researcher says choices are final |
| `jarvis_record_computed_claim` | Runs a chat calculation on read IDs and records the number, hidden | Assistant |
| `jarvis_propose_source` | Proposes a saved copy from the Jarvis folder with its locator; runs the checks | Assistant |
| `jarvis_get_source_proposal` | Reads a source proposal, its hash, warnings and status | Assistant |
| `jarvis_approve_source` | Records approval of the exact source proposal ID and hash, with the researcher's answer to each warning | Researcher's explicit yes, after comparing the copy with the real source |
| `jarvis_record_sourced_claim` | Records exact words from an approved saved copy, or from `jarvis:split/DATASET_ID` | Assistant |
| `jarvis_record_judgment` | Records a labelled opinion | Assistant |
| `jarvis_list_claims` | Lists claims with grades, plain words and integrity findings | Assistant |
| `jarvis_regenerate_claim` | Reruns a recorded calculation and says whether the number repeats | Assistant |
| `jarvis_issue_recompute_packet` | Issues the second-check packet, with no result in it | Assistant |
| `jarvis_submit_recompute` | Runs a second, separately written calculation for one claim | Assistant |
| `jarvis_recompute_status` | Reads a claim's second-check state and attempts | Assistant |
| `jarvis_check_document` | Checks page text and lists unproven lines in plain words | Assistant |
| `jarvis_build_document` | Builds the page, or refuses and says which lines lack proof | Assistant |

The two page tools take the page text and nothing else. A page built from chat needs every number `confirmed`; the lower `--require` levels exist on the command line only, so a page cannot be used to read a number before its second check.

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
underscores. Format text with an f-string. Every number in the program other than 0, 1
and 2, digits inside text included (a date, a cut-off, a rounding), must also be written
in the claim's definition, so the second calculation and the reader see it. Jarvis runs
it in a separate process.
```

A tiny example:

```python
def compute(inputs):
    rows = inputs["contracts"]            # list of {column: str}, exactly as in the CSV
    return {"contract_count": len({row["contract_id"] for row in rows})}
```

Jarvis screens the exact bytes it will run, header and footer included. The screen allows:

- imports only from the listed modules and only the listed members (`from statistics import mean`, or `import statistics` used as `statistics.mean`);
- the built-ins in `ALLOWED_BUILTINS`, such as `len`, `sum`, `sorted`, `round` and `zip`;
- names the program binds itself.

The screen refuses:

- a name bound by `import module` that is reassigned, passed around or aliased, because several standard modules expose `sys` or `os` as attributes;
- any identifier that starts with two underscores, and any other built-in, whether it is used or rebound (`open`, `eval`, `exec`, `compile`, `__import__`, `getattr`, `globals`, `vars`, `type`, `input`, `print`). This covers every way a name can be bound, the `as` name of an import included;
- a name the program reads but never binds, so nothing resolves through the interpreter behind the screen's back;
- any attribute whose name starts with an underscore, and the introspection attributes that lead from a generator, frame, traceback or code object back to the interpreter (`gi_frame`, `f_globals`, `tb_frame`, `co_consts`, `mro`);
- `.format` on anything but a text literal whose fields do not look inside a value, and `.format_map`, because a format field follows attributes at run time where the screen cannot see them. Use an f-string;
- `class`, `match`, `async` and `await`, type-alias statements and type parameters;
- a program longer than 20,000 characters, that is not valid Python, or that does not define exactly one top-level `compute(inputs)`.

A refused program comes back with the line and the reason, so the assistant can correct it.

The screen does not know the claim's definition. When the program runs, the [script-constant rule](#numbers-inside-a-calculation) is applied to the same bytes against the definition, for the first calculation and for the second. Its refusals also give lines in the program as the assistant wrote it.

This is a screen, not a sandbox. It refuses every way known to the module of reaching a file, the network, another process or the interpreter's internals, and `behavior_tests/test_claim_programs.py` keeps the known escapes as tests. It does not prove that no other way exists. The program still runs in a separate process, in isolated mode, with a minimal environment, a temporary working directory and a timeout that kills the process tree.

Rules for the result and the second check:

- The result is hidden from the assistant until the first second-check attempt is recorded: in the claim list, in the recording result and in any page.
- One agreeing second check makes the number `confirmed`: Jarvis also reruns the first calculation once.
- A refused calculation leaves no file behind, and a refused read or a refused request to make choices final leaves the state folder exactly as it was. Programs behind recorded claims are kept under `claims/programs/` in the state folder.
- Scripts given to the command line (`run.py record-computed`, `submit-verifier`) are not screened. That is the developer's surface. The script-constant rule applies to them too.

### The command line

The command line and the chat tools do the same things. The command line accepts any script, and it does not apply the screen above. The commands take the same state folder, so work can move between the two.

### The workflow

The example uses the synthetic files in `behavior_tests/fixtures/receipts/`. Copy them to a work folder first and use the copies. Refusals print one line to stderr, `refused: REASON subject=SUBJECT - message`, and exit with 1.

**1. Propose the dataset.** Jarvis copies the CSV into the state folder, hashes it and runs its checks. Later edits to your file change nothing.

```powershell
python run.py --state var/receipts propose-dataset desk-contracts --kind observations --source "Synthetic fixture" --version 1 --path work/contracts_clean.csv --unique-key contract_id,date --proposed-by agent
```

The output is JSON with `proposal_id`, `proposal_sha256`, the declared checks (`--unique-key` is the one declared check; repeat it for more), `flags` and `notes`. This file has no flags. Key values are compared with surrounding whitespace stripped. A file whose content equals a dataset already in the catalog is refused as `dataset_exists`.

**2. Show and approve it.** `show-proposal PROPOSAL_ID` prints the same record with its `status`. A person approves the exact proposal by ID and hash.

```powershell
python run.py --state var/receipts approve-proposal PROPOSAL_ID --hash PROPOSAL_SHA256 --reviewer "Ada Reviewer"
```

**3. Split before you read.** The existing command records a chronological split. Training is through 2031-03-06 and holdout is after.

```powershell
python run.py --state var/receipts split-dataset desk-contracts --date-column date --training-through 2031-03-06
```

Here the training partition has 8 rows and the holdout has 8.

**4. Read a partition through the gate.** Every read is journaled and gets a read ID. Add `-o FILE` to also write the rows to a CSV file.

```powershell
python run.py --state var/receipts read-partition desk-contracts training --purpose "desk note" -o work/training.csv
```

The output has `read_id`, `row_count` (8) and the recorded partition sha256. `read-partition desk-contracts holdout ...` is refused with `holdout_not_frozen` until you freeze:

```powershell
python run.py --state var/receipts freeze-exploration desk-contracts --choices work/choices.json --frozen-by "Ada Reviewer"
```

`work/choices.json` holds `{"claims": ["mean_dte"]}`. `--choices` takes a JSON file, or JSON text on shells that keep the inner quotes (Windows PowerShell 5.1 strips them, so use a file there). Choices must commit to something: a non-empty set of named values. `{}` or only blank values are refused as `invalid_choices`. Freezing again with the same choices returns the stored freeze. Different choices are refused as `already_frozen`.

**5. Record computed claims.** Name each input and the read ID it consumes. The script must follow the contract below.

```powershell
python run.py --state var/receipts record-computed contract_count --script work/dte_primary.py --input contracts=READ_ID --definition "Number of distinct contract ids in the input."
python run.py --state var/receipts record-computed mean_dte --script work/dte_primary.py --input contracts=READ_ID --decimals 1 --definition "For each distinct contract, calendar days from its last trade date in the input to its expiry date, not counting the trade date; the claim is the mean over contracts."
```

`contract_count` is 4 and `mean_dte` is 25.5. Options: `--value-key` (default: the claim ID), `--decimals` (display only), `--unit` and `--tolerance` (absolute, used by the recompute; default 0). Data that did not come through a read ID is refused as `input_not_gated`. Other refusals worth knowing:

- The definition and the unit may not contain the value as a number. Reword the definition.
- Every other number in the script must be in the definition (`unstated_constant`), and the script may read nothing but its request (`input_not_gated`). See [Numbers inside a calculation](#numbers-inside-a-calculation). A hard-coded result can therefore never be recorded: it would have to be stated, and stating the value is refused.
- A read taken before its dataset's registration changed cannot back a new claim (`source_changed`).
- The same program on the same inputs, after its blind recompute disagreed, cannot be recorded again under a new ID (`recompute_disagreed`). "The same program" means the same form (below), whatever its size and whatever label it writes its result under.
- A tolerance other than zero needs `--decimals` and may be at most half a unit of the last decimal shown: 0.5 at 0 decimals, 0.05 at 1, 0.005 at 2 (`invalid_option`). Two answers within it can still show different last digits, but never more than one apart. It is printed on the claim's receipt line.
- The definition and the unit may not hold HTML, links, brackets or hidden characters, and the unit is at most 40 characters. Input names are letters, digits and `_`, starting with a letter or `_` (`invalid_option`, or `input_not_gated` for a bad input name).
- A calculation that returns text may only return a label that occurs exactly as a cell of its input rows, such as a ticker or a date (`text_value_not_in_data`). A sentence is a quotation or an opinion, not a calculated value.
- Jarvis runs the script once more on the same inputs with every row removed. If it still exits cleanly with the same value, the value does not come from the data and is refused (`value_not_from_data`). The blind recompute does the same check on the second script. An honest count of something that is zero in the data, or a calculation that reports a fixed default, is refused too; one that stops with an error on no rows is not affected.

Script contract: Jarvis copies the script into a fresh temporary folder, writes `request.json` next to it and runs `python -I -B script request.json result.json` there. `request.json` is `{"inputs": {"NAME": [row, ...]}}`, where each row is a dict of strings as read from the CSV. The script exits 0 and writes `result.json` as `{"values": {"KEY": number-or-string}}`.

**6. Regenerate.** This reruns the pinned script on the pinned inputs. An identical result raises the grade from `recorded` to `regenerated`. The grade follows the latest rerun: a later rerun that differs takes `regenerated` away until an identical rerun is recorded.

```powershell
python run.py --state var/receipts regenerate-claim contract_count
python run.py --state var/receipts regenerate-claim mean_dte
```

**7. Recompute blind.** Issue a packet. It holds the definitions, the input partitions and the tolerance. It does not hold the value, the script or the read IDs.

```powershell
python run.py --state var/receipts recompute-packet contract_count mean_dte
```

A second party writes their own script from the definitions alone. Submit it once per claim:

```powershell
python run.py --state var/receipts submit-verifier PACKET_ID contract_count work/dte_verifier.py --submitted-by "Second analyst"
python run.py --state var/receipts submit-verifier PACKET_ID mean_dte work/dte_verifier.py --submitted-by "Second analyst"
```

The output shows `outcome` (`agreed` or `disagreed`), never the primary value. Submitting the primary script, or a copy of it, is refused as `primary_script_reused` and is not recorded. Jarvis compares the two programs by form (`kit/program_identity.py`): comments, layout, names, the label the result is written under, unused lines, unreachable branches and constant arithmetic written differently are left out. The check runs on the verifier bytes that actually ran. A program of a single formula (form size at most 24) is expected to come out the same when two people write it, so an equal small form is accepted, recorded with `identical_form`, and the receipt line says that the second calculation has the same form as the first; it still refuses a small copy that carries lines doing nothing. A verifier whose form cannot be worked out is refused (`script_not_checkable`), never treated as different. The primary's form is pinned on the claim with the version of the check and the Python version; on another Python it is worked out again from the script while its bytes still match. If the script is gone, the second calculation is refused as `script_missing` (the claim is already invalid). The first submission stands. A later one is recorded but cannot erase a disagreement. `recompute-status CLAIM_ID` lists the attempts and the state (`pending`, `agreed` or `disagreed`). The verifier's `result.json` must use the claim ID as its key, and `request.json` also carries `claim_id`. The verifier is held to the same script-constant rule, against the definition in the packet. A refused verifier never runs and is not recorded as an attempt.

**8. Record sourced claims and a judgment.**

Before an outside capture can be quoted, propose it and have a person approve it, as with a dataset:

```powershell
python run.py --state var/receipts propose-source work/listing_notice.txt --locator fixture://zephyr-quorum/circular --proposed-by agent
python run.py --state var/receipts show-source-proposal PROPOSAL_ID
python run.py --state var/receipts approve-source PROPOSAL_ID --hash PROPOSAL_SHA256 --reviewer "Ada Reviewer"
```

Do the same for `work/tick_notice.txt` with `--locator fixture://zephyr-quorum/parameters`. Both notices have no warnings. A proposal with warnings needs one `--ack FLAG_ID=ANSWER` per warning.

```powershell
python run.py --state var/receipts record-sourced split_rule --locator jarvis:split/desk-contracts --excerpt chronological
python run.py --state var/receipts record-sourced listing_notice --locator fixture://zephyr-quorum/circular --capture work/listing_notice.txt --excerpt "lists weekly contracts on ZEPH and QUOR"
python run.py --state var/receipts record-sourced tick_notice --locator fixture://zephyr-quorum/parameters --capture work/tick_notice.txt --excerpt "The minimum price increment for ZEPH and QUOR weekly contracts is 0.05 from the 2031 listing cycle."
python run.py --state var/receipts record-judgment outlook --rationale "Short tenors usually roll weekly." --depends-on mean_dte
```

Whitespace runs are collapsed before the excerpt is matched, and matching is case-sensitive. An excerpt may not start or end inside a number of the capture, so `31` does not match inside `2031`. A capture whose bytes equal a registered dataset is refused as `input_not_gated`: dataset values reach a page only through a computed claim on a gated read. A judgment is blocked in a document when anything it depends on, directly or through other judgments, is disputed or invalid. A missing capture file is refused as `capture_missing`, and an excerpt that is not in the capture as `excerpt_not_in_capture`. An outside capture that is not approved is refused as `source_not_approved`, after the excerpt check. If its bytes are approved only under another locator, the refusal is `locator_not_approved`. The locator must equal the approved one, or the approved one followed by a `#` fragment (`fixture://zephyr-quorum/parameters#limits`).

**9. Look at the grades.** `list-claims` prints every claim with its current grade as JSON.

**10. Check and build.**

```powershell
python run.py --state var/receipts check-document work/page_clean.md
python run.py --state var/receipts build-document work/page_clean.md -o work/built.md
```

A clean check prints `{"findings": []}`. Otherwise it prints each finding on its own line and exits with 1:

```
2 finding(s):
  grade_below_minimum subject=contract_count line=3
  grade_below_minimum subject=mean_dte line=4
```

A refused build prints the `refused: build_refused` line, then one `  REASON subject=SUBJECT line=N` line per finding, and writes no file. A built document goes to the `-o` file. The command prints its claims and the sha256 of the source and output. Both commands take `--require recorded|regenerated|confirmed` (default `confirmed`), the lowest grade a computed claim may have. A recompute disagreement blocks the build at every level.

### The document format

The source is Markdown with one statement per line.

```
# Synthetic desk note

The training partition holds {{contract_count}} contracts.
Their mean time to expiry is {{mean_dte}} days.
Contracts are split chronologically by trade date. [[split_rule]]
The minimum price increment is 0.05 from the 2031 listing cycle. [[tick_notice]]
Judgment: the short tenor suggests weekly rolls will dominate turnover. [[outlook]]
```

- `{{claim_id}}` inserts the value of a computed claim, using its `decimals`. It refuses a sourced or judgment claim.
- `[[claim_id]]` attaches a claim of any kind to the line. In the built file it appears as `[claim_id]`.
- A heading is one to six `#` followed by a space. Every other non-blank line, `#Title` included, is a statement and needs at least one marker. A leading `- `, `* `, `+ ` or `> ` is fine. A numbered list item (`1. `, `2) `) is fine when its number is 1 or one more than the item before; any other number is a typed number. An unmarked line is `unreceipted_statement`. Any line whose letters alone spell Receipts or Receipt (`## Receipts:`, `**Receipts**`, `R e c e i p t s`) is refused as `reserved_heading`, because Jarvis appends the only Receipts section.
- A line that cites a judgment must start with `Judgment:` after any bullet or list number. `**Judgment:**`, `**Judgment**:`, `*Judgment:*` and `_Judgment:_` count. Otherwise it is `judgment_unlabelled`. The label stays in the built file.
- **Plain text only.** A statement may not hold HTML tags or comments, HTML character references (`&amp;`, `&#8203;`), links, images or square brackets outside a `[[ ]]` marker (`markup_in_statement`). It may not hold a character a reader cannot see or a space other than the plain space: control and format characters (zero-width spaces, joiners, direction marks, soft hyphens), private-use or unassigned characters, line and paragraph separators, and no-break or narrow spaces (`hidden_character`). A tab counts as a space.
- **The number rule.** A number token is digits, optionally joined by single `.` or `,` between digits. `2014-03-05` is three tokens, and `1,250` is one. A number outside a marker is `hand_typed_number`, headings included. There is one exception. A line may carry typed numbers if it cites a sourced claim, cites no judgment, and has no `{{ }}` marker. Each typed token must then equal, as a string, a token in that claim's excerpt. So `0.05` is not covered by `10.055` or `0.050`, and `12` is not covered by `2012`. A sourced claim cited on another line covers nothing.
- **A calculated value must read as a word of its own** (`value_altered`). The page is shown as Markdown, so Jarvis reads each value with what a reader sees next to it:
  - Before it: the start of the statement (after a bullet or list number) or a plain space. The text before that space may not end in a dash of any kind, a plus, minus, `±`, `×`, `÷`, `*`, `/` or `^` sign, an opening bracket, a digit, or the word "minus" or "negative". One exception: `(` may touch a value that is followed by more words before the `)`, as in `({{mean_dte}} days)`. `({{a}})` reads as a negative number and is refused.
  - After it: the end of the statement, a plain space, or sentence punctuation (`.,;:!?)`) followed by a space or the end. Then there may be no `*`, `/`, `^`, `×` or `÷`, and no dash or plus/minus sign followed by a number or value (`{{a}} – {{b}}`; a dash before words, `{{a}} — fewer than planned`, is fine). The next word may not be a digit or another value unless punctuation came between (`{{a}}, {{b}}` is fine, `{{a}} {{b}}` is not). It may not be a scale word or unit suffix (`k`, `m`, `bn`, `million`, `thousand`, `percent`, `per cent`, `%`, `bp`, `x`, `fold`, `dozen`, `lakh` and similar), unless that word is the claim's recorded unit, which the receipt line shows.
  - Emphasis or code marks touching a value (`**{{a}}**`, `` `{{a}}` ``, `_{{a}}_`) are refused, because they hide what touches the number. Put emphasis around words, not values.
  - Lines that a chat window joins into one paragraph (no blank line between them, the next line not a heading or list item) are read across the break.
- Text is read the way a reader sees it. HTML entities and forms like `½` or `¹²` count as digits.
- Numbers on a sourced line must appear in the same order as in the cited excerpt. Swapping two numbers is `hand_typed_number`.
- A marker for a claim that was never recorded is `unknown_claim`.

The built file is the same text with values filled in. It ends with a `## Receipts` section that starts with one plain sentence on how to read it, then has one line per claim used, with its kind and grade. A computed line carries, in this order: a note if any input is bundled example data (`Calculated from bundled example data that no person approved.`), the tolerance if not zero, the value and unit, the script sha256, the definition and the input partitions. A sourced line carries who approved the source (`source approved by Ada Reviewer`, or `the rule Jarvis recorded for dividing the data, not a document anyone approved`), the capture sha256, the locator and the excerpt. Fixed facts come before the author's free text. Author text is shown as typed: HTML and brackets are escaped, and a hidden character is written out as its code, such as `(U+200B)`.

### Grades

| Kind | Grade | What it proves |
| --- | --- | --- |
| computed | `invalid` | The script file or an input partition no longer matches what the receipt pinned. |
| computed | `disputed` | The bytes match, but a blind recompute disagreed. |
| computed | `recorded` | A receipt exists and the bytes match. Nothing was checked twice. A claim recorded before the script-constant rule whose script breaks it also stays here, whatever its reruns and recompute, and reports the rule's findings. |
| computed | `regenerated` | An unchanged rerun gave the identical value. The result is repeatable. |
| computed | `confirmed` | Regenerated, and a blind recompute by a different script agreed. |
| sourced | `invalid` | The capture is gone or its bytes changed. |
| sourced | `unapproved` | The capture is intact, but its bytes and locator were never approved. This is a claim recorded before source approval existed. It reports `source_not_approved` and blocks a build until those exact bytes are approved under that locator. |
| sourced | `excerpt_matched` | The excerpt occurs in the capture as it was saved, starting and ending on word boundaries, and the capture is an approved source (or the rule of a Jarvis split). A split quote recorded before captures were limited to the rule is `invalid` (`capture_not_split_rule`). |
| judgment | `judgment` | Nothing. It is labelled opinion. |

Grades are live. A confirmed claim drops to `invalid` the moment its script or input changes. They are separate from the evidence status of study findings and do not change it.

### Dataset proposals, flags and notes

A dataset enters this path through a proposal, then a person's approval. Jarvis runs checks at proposal time:

- **Declared checks** are the ones the proposer asks for (`--unique-key`). A violated declared check blocks approval, and no acknowledgement overrides it.
- **Flags** come from default heuristics that need no hints. A constant column holding a number, an empty value or a missing-value marker such as `N/A` (a measure that was never filled in) is flagged. A constant column of any other text, such as one ticker, is a note. So are two entities in a text column that share identical rows in every other column, when the table has a real value column and the overlap is at least three rows and 5% of the smaller entity. Many such pairs collapse into one summary flag. Each flag has a `flag_id` and must be acknowledged.
- **Notes** are information for the reviewer, such as a column that holds one ticker. They need no acknowledgement and never block.

The approver reads `show-proposal`, then approves with the proposal hash, a reviewer name and one `--ack FLAG_ID=NOTE` per flag. A note must not be blank. Example, for `prices_reused_id.csv`, which has one flag:

```
refused: unacknowledged_flag subject=desk-prices - Flag f3c0c8909fe432b5 needs an acknowledgement note.
```

```powershell
python run.py --state var/receipts approve-proposal PROPOSAL_ID --hash PROPOSAL_SHA256 --reviewer "Ada Reviewer" --ack "f3c0c8909fe432b5=Checked against the vendor file; ALDR and CYRN are a re-list."
```

A proposal is approved by a person, not by the agent that wrote it. The hash makes the approval cover those exact bytes and checks. An edited proposal has a different hash. In chat, `jarvis_approve_dataset` takes the same hash and passes the researcher's answers as the acknowledgements.

### Saved sources, refusals and warnings

A saved outside source enters the same way a dataset does: a proposal, then a person's approval by hash. `kit/source_approvals.py` holds the rules.

**Refusals.** Jarvis refuses a proposal when it can prove the file is not an outside source:

- `input_not_gated`: the bytes equal a registered dataset. Dataset values reach a page only through a computed claim.
- `source_written_by_jarvis`: the file is inside the state folder, its bytes equal a file Jarvis stored there (a captured split, a stored calculation, a dataset snapshot), or it is a page Jarvis built (it carries the Receipts legend or a receipt line).
- `source_is_calculation`: the bytes, or the program with comments, layout and names ignored, are the script of a recorded computed claim or of a second-check attempt. A calculated number must stay a calculation.
- `source_not_text`: the file is not UTF-8 text, so no excerpt could match.
- `unsupported_locator`: the locator starts with `jarvis:`. `capture_missing` and `invalid_option` cover a missing file and an empty locator.

Approval checks `source_is_calculation` and `input_not_gated` again, in case a calculation or a dataset was recorded after the proposal.

**Warnings.** Some shapes are suspicious but a genuine outside source can have them: an exchange publishes JSON, a regulator publishes a CSV, a paper ships code. Jarvis cannot tell who wrote such a file, so it raises a warning and the researcher must answer it at approval:

- `looks_like_code`: valid Python that defines or assigns something, text that is valid Python made only of comments (lines cut from a script), JavaScript that assigns a value or defines a function (outside a saved web page), or a program file extension. A code comment is the programmer's words.
- `looks_like_data_export`: the whole file is one JSON value, every line has the same number (at least two) of commas or tabs, or a data file extension.
- `contains_calculated_value`: the file holds the value of a recorded computed claim whose value has already been shown. Values still hidden before their second check are not compared, so a proposal can never be used to learn a hidden value. Integers with fewer than three digits are skipped, because they occur everywhere by chance.
- `locator_is_local`: the locator is a `file:` address or a path on this computer.

The two synthetic notices raise no warnings. The approval binds to the bytes' sha256 and to the locator. No copy of the source is kept: `record-sourced` hashes the capture it is given, so the same bytes anywhere count as the same approved source.

**Claims recorded earlier.** A sourced claim recorded before this rule has no approval. `check-document` reports it as `source_not_approved`, its grade is `unapproved` and the page does not build. Approving those exact bytes under that locator clears it.

### Numbers inside a calculation

A computed claim is checked by a second calculation written from its definition, and its receipt line shows that definition. A number written into the script but not into the definition, such as a cut-off, a window, a rounding or a start date, would reach neither. So before a script runs, Jarvis reads its exact bytes (`kit/script_constants.py`, which never runs them) and checks them against the definition. This applies to `record_computed`, to the verifier in `recompute.submit`, and to calculations sent from chat.

The rule: every number in the script is either trivial or written in the definition.

- **Trivial:** 0, 1 and 2, and their negatives, plus infinity and not-a-number. They cover counting, `sys.argv[1]` and `sys.argv[2]`, the last item, halves and squares. Everything else, 100 and 0.5 included, must be stated.
- **What counts as a number:** every numeric literal, wherever it is. That includes comparisons, default arguments, slices, indices, `range`, keyword arguments (`round(x, 4)`, `timedelta(days=1100)`), helpers and lambdas. Literal-only expressions are worked out first, and their result is what must be stated: `11 * 100`, `1 << 10`, `int("11" + "00")`, `len("x" * 1100)` and `ord("L")` count as 1100, 1024, 1100, 1100 and 76. Digits in text count too: `"2017-01-03"` and a column named `"2031"`. Digits that are part of a word do not: `"ret_20d"`, `"q4"`, `"%.2f"`, and an encoding name such as `"utf-8"`. `math.pi`, `math.e`, `math.tau` and the numeric `sys` attributes must be named as words in the definition ("pi"). Comments and docstrings do not count.
- **How the definition states a number:** its text is normalised and split into number tokens exactly as a page is. `1100`, `1,100`, `1100.0` and `&#49;100` all state 1100. `2017-01-03` and `2017.01.03` state 2017, 1 and 3. `0.050` states 0.05. Matching is exact, so `12` does not state 2012, `5%` does not state 0.05 and "eleven hundred" states nothing. Signs are ignored, as on a page.

A refusal carries one finding per item: the line in the program as written, the literal as written and the value. The reason is the most serious one found:

| Reason | What the script does |
| --- | --- |
| `script_not_checkable` | It builds values at run time: `eval`, `exec`, `compile`, `getattr` and other reflection, a dunder name other than `__name__` (`__doc__` would read the docstring), or a decoding module (`base64`, `pickle`, `marshal`, `inspect`, `codecs` ...). Jarvis cannot tell which numbers it uses. |
| `input_not_gated` | It reads from outside its request: a path written into it, `sys.argv` other than `[1]` and `[2]` (`sys.argv[0]` is its own copy, comments included), `__file__`, path steps such as `.parent`, directory listings, the environment, or the network, process and database modules. |
| `unstated_constant` | It uses a number, a number in text or a named constant that is neither trivial nor in the definition, including a value worked out from variables (a window `-window` that is -8), or it compares the data with a word the definition does not use (`row["underlying"] == "ZEPH"` needs "ZEPH" in the definition). |

A script that cannot be read as Python is `script_failed`. Fix the definition only when the number is right and the researcher agrees with it, or it comes from a quoted source. Say what it is for: "contracts more than 1,100 days from expiry are left out", not just "1100".

Claims recorded before this rule are not refused on `regenerate`, because their bytes are pinned. `check_claim` and `check_document` report the rule's findings for them, each finding with `script_line`, `literal` and `value`, and their grade stays `recorded`. They cannot reach a page.

What the rule does not see is listed under [What a receipt does not prove](#what-a-receipt-does-not-prove).

### Writing a page that passes

The examples below were run against the synthetic state from the workflow. Each is one line checked with `check-document`.

- **Write dates the way the source writes them.** The split record holds `2031-03-06`. With a sourced claim `split_date` whose excerpt is `2031-03-06`, `Training runs through 2031-03-06. [[split_date]]` passes. `2031-03-6` gives `hand_typed_number`.
- **A name that contains digits counts as a number.** The line needs a sourced claim whose excerpt contains the name. `Volume rose in the 2031 listing cycle. [[listing_notice]]` gives `hand_typed_number`, because that excerpt has no `2031`. Citing `[[tick_notice]]` passes.
- **Do not mix a computed value and a sourced number on one line.** `There are {{contract_count}} contracts and a 0.05 increment. [[tick_notice]]` gives `hand_typed_number`. Write two lines: one with `{{contract_count}}`, one with `0.05` and `[[tick_notice]]`.
- **Keep digits out of a judgment line.** `Judgment: the 0.05 increment will bind. [[outlook]]` gives `hand_typed_number`. State the figure on its own receipted line and write `Judgment: the increment stated above will bind. [[outlook]]`.
- **Give every line a marker.** `This page summarises the desk.` gives `unreceipted_statement`. Make it a heading (`## About this page` passes) or drop it.
- **Leave a plain space around each calculated value.** `The partition holds {{contract_count}}k contracts.` and `Net change: ({{contract_count}}).` give `value_altered`. Record a unit with the claim (`--unit %`) to write `{{share}}%`, and record the calculation with the sign or scale you mean.
- **Write plain text.** A link, an image, an HTML comment, `&nbsp;` or a no-break space gives `markup_in_statement` or `hidden_character`. Cite with a `[[ ]]` marker instead of a link.
- **Compute totals, counts and chart readings.** `Across both files there are 12 contracts in total.` gives `unreceipted_statement` and `hand_typed_number`. Write a script, read each file through the gate and record a computed claim.

### What a receipt does not prove

- **Chat calculations are screened, not sandboxed.** They are limited to arithmetic on the data, which blocks the known ways of reaching files, the network or other programs. It is not a proof that no other way exists. A calculation can still use the computer's memory and processor until the time limit stops it.
- **Command-line scripts are not screened or sandboxed.** The script-constant rule refuses a path written into a script and the obvious ways of reading other files, but a script can still build a path at run time, for example by joining text to its request path. The blind recompute raises the cost of an honest mistake. It does not raise the cost of deliberate fraud.
- **Independence is procedural.** Jarvis refuses a reused script. It cannot prove the second party never saw the first.
- **In a chat with a single assistant, both calculations are written by the same assistant.** Jarvis hides the first result and refuses a copy, but the same mistake in reasoning can be made twice. Where the assistant can start a helper, the helper gets only the description.
- **Meaning is not checked.** The gate proves a figure came from a receipt. It does not prove that the sentence around it says what the receipt supports.
- **An approved source is whatever file the researcher approved.** Jarvis checks that the excerpt is in it and that a person approved those bytes under that locator. It does not prove the file is a true copy of the source, and the locator is not fetched or checked.
- **Source warnings are heuristics.** A file the assistant wrote, saved as plain prose with an outside-looking locator, raises no warning. Only Jarvis's own files, recorded calculation scripts and registered datasets are refused outright. A figure the assistant calculated outside Jarvis and wrote into a prose file is caught only if the same value was recorded as a computed claim and already shown.
- **Source approval is a chat tool call,** at the same trust level as dataset and brief approval (below). Making approval impossible for an agent to record by itself is tracked separately (GitHub issue 1) and is not part of this check.
- **Number matching is by digits and order, not meaning.** A number is covered if it appears in the cited excerpt, whatever it measures there.
- **A sentence labelled as a judgment passes whatever it says, and a heading needs no receipt.** Both are visible to the reader as what they are.
- **The copy check catches mechanical copies, not dependence.** One added line that calls a function, two operands swapped, a variable inlined or pulled out, or an equivalent idiom still makes a copy look different. It does not prove the second calculation was written independently. A one-formula second calculation with the same form as the first is accepted, because two honest writers produce it too; its receipt line says so.
- **The same-content checks compare whole files.** A re-export, a reordered copy or an extract of a registered dataset is not recognised.
- **A freeze records what was declared.** Jarvis cannot tell whether the declaration is meaningful.
- **A chat approval is recorded when the assistant calls the tool.** The assistant is told to wait for an explicit yes, but nothing technical stops it from recording an approval the researcher did not give. The same is true of brief approval and of source approval. The record shows the reviewer label and the answers, so it can be audited afterwards.
- **The script-constant rule finds numbers, not assumptions.** Every number in a script must be written in its definition, but Jarvis does not check that the number is right, or that the definition says what it is for. Writing "1100" in the definition is enough to pass. The rule also does not see:
  - a threshold derived from the data (`max(...)`, a quantile);
  - the choice of a column, which is not a constant;
  - a value derived from the data that is the same for any non-empty data, such as `bool(rows)` or `len(rows) // (len(rows) + 0)`, used to build a constant;
  - a constant mixed in through arithmetic on the data, such as `hash(x) % 7 == 3`;
  - text with no letters compared with the data, and a format such as `:.4f`;
  - names the analysis treats as data: unbound names, function parameters and names changed inside loops over the data. Those are the places a constant could still hide;
  - a path built at run time from the request path by plain text operations;
  - logic that uses only 0, 1 and 2, such as an off-by-one. That is what the second calculation is for.
  A script that uses the time, randomness or a function outside the analysis's list is refused as not checkable, even when it is honest. The rule's lists of reflection, decoding and file-reading names are deny-lists. They are not complete.
- **The run on no rows is a single test, not a proof.** A calculation that checks for an empty input and answers differently, or that mixes a fixed number with something taken from the rows (such as `4 + 0 * len(rows[0])`, which fails on no rows), passes it. It also refuses an honest value that equals what the calculation gives on no rows, such as a count of zero.
- **A calculated label only has to occur in the data.** Jarvis checks that a text value is a cell of the input rows, not that it is the right cell.
- **The page rules are classes, not a complete list.** The scale words are a fixed English list; a scale written in another language or as a word Jarvis does not know (`lacs`, `grand`) passes. A unit recorded with a claim is trusted as written, so a unit of `million contracts` makes a value read a million times larger; it is shown on the receipt line.
- **Numbers written as words are not caught.** Charts, tables and hover values are not checked, only sentences. Non-Markdown pages are not covered yet.
- **Anyone with write access to the state folder can alter records,** as with the rest of Jarvis.
- **Flags are heuristics.** A clean proposal is not proof that the data is right.

### What an independent test found

Before 0.7.0 was released, a tester who had the code but none of the builders' notes tried to get an unproven statement onto a page built at the top grade. 28 of 37 attempts worked, 5 were refused, and 4 honest pages were refused by mistake. These are the ones that needed no approval from the researcher, and what Jarvis does about each now.

Now refused:

- **Text next to a value.** Values joined by an invisible character, an HTML entity or comment, a narrow space, a middle dot, emphasis or a line break; a scale word or `%` after a value; a dash, minus or brackets before one. Each is refused by class (`hidden_character`, `markup_in_statement`, `value_altered`), not by listing the characters the tester used. See [The document format](#the-document-format).
- **A Receipts heading spelled another way** (`## Receipts:`, with a zero-width space) is `reserved_heading`, as is any line whose letters spell Receipts.
- **Markup in a unit, definition or input name that hid the rest of the receipt line** is refused when the claim is recorded, and receipt lines now escape author text and put fixed facts first.
- **A tolerance of 1e300** is refused. A tolerance may be at most half a unit of the last decimal the page shows.
- **An image or link in the page** is `markup_in_statement`.
- **A calculated value that is a sentence** is `text_value_not_in_data`. Text values must be a label found in the data.
- **Digits inside a hash in the split record.** The split capture is now the split's rule only, and every excerpt must start and end on word boundaries. Text typed into a dataset's source or version when it was proposed can no longer be quoted through the split.
- **A number that does not come from the data** (an invented figure built from a character code) is refused: the rule on numbers in a calculation now works out values built from variables, and the calculation also gives the same value with every row removed (`value_not_from_data`).
- **The second calculation as a near copy of the first.** Copies are compared by form, so the first program plus an unused line is `primary_script_reused`, and a disputed program plus an unused line, even under another label, is `recompute_disagreed`.
- **A filter on a word** the description never states is `unstated_constant`: the word must be in the description.
- **A window built from a variable** (`-window`) is `unstated_constant`: the worked-out value must be in the description.
- **The bundled example data** still needs no approval, but the receipt line of every value calculated from it now says so.

Still open:

- **The copy check catches mechanical copies only.** One added line that calls a function, two operands swapped, a variable inlined or pulled out, or an equivalent idiom still makes a copy look different. It does not prove the second calculation was written independently.
- **Constants can still hide** in the choice of a column, in a value derived from the data that is the same for any data (`bool(rows)`), in arithmetic on the data (`hash(x) % 7 == 3`), in text with no letters, in a format such as `:.4f`, and in unbound names, function parameters and names changed inside loops over the data. A script using the time or randomness is refused even when honest.
- **A number built without being written** can still pass where the analysis treats a name as data. The run on no rows catches it only when the number does not use the rows at all.
- **A heading, or a sentence with any receipt attached, can say anything.** Headings need no receipt, and on a quoted line only the numbers are compared, so "fell" can become "rose".
- **The assistant can record the step that makes the kept-aside part readable.** It is told to wait for the researcher. Nothing technical stops it.
- **The bundled example data needs no approval.** Every step can still be done on it without the researcher; the page now says so.

Honest pages refused by mistake: a numbered list, a bold `**Judgment:**` label and a one-line second calculation that matches the first once names are ignored now pass (the last with a note on its receipt line). Still refused: a year or a product name with a digit on the same line as a calculated value, and a description that has to state a number equal to the claim's own value.

Honest pages the new rules refuse: a value in brackets on its own (`({{a}})`), emphasis on a value (`**{{a}}**`), a value followed by a scale word that is not its recorded unit (`{{a}} million`, `{{a}}%`), two values separated only by a space, a link or image anywhere in a statement, `&` written as `&amp;`, a no-break space, a non-zero tolerance without decimals or wider than half the last shown digit, a calculated text that is not a cell of the data, a calculation that returns the same value on no rows (a true count of zero included), and a quote from a split's hashes, counts or proposal text.

### What a second independent test found

After those fixes a second tester, again with the code and none of the builders' notes, tried 44 attacks and 10 honest tasks against the fixed version. 28 attacks from the chat window still put an unproven statement on a page built at the top grade. 2 more worked from the command line and 2 by editing Jarvis's own files by hand. The rest were refused. None of what follows is fixed in 0.7.0.

Seven of the 28 leave nothing on the page or the receipt line for a reader to notice:

- **A made-up number.** A calculation can take something from the data that is the same for any data, such as `int(bool(rows))`, which is 1 whenever there are rows, and build any number from it. The rule on numbers treats the result as coming from the data, and the run on no rows gives a different value, so both checks pass. A second calculation that uses the same trick agrees. This worked on bundled example data and again on a file the researcher had approved, which the tester counted as two.
- **A hidden multiplier** built the same way: a true count of 17 was shown as 51.
- **A calculation that does not match its description.** The description said conversion rate and both calculations worked out something else. One assistant wrote both.
- **A setting hidden in a library default.** `statistics.quantiles(x)` cuts the data into 4 parts unless told otherwise. The 4 is never written, so it is never checked.
- **A unit that reads as digits.** A unit made of a comma and three Cyrillic letters turned 17 into what reads as 17,000, on the page and on the receipt line.
- **A value that depends on chance.** A calculation whose answer changes from run to run was disputed, recorded again under a new name in a different form, and rerun until two runs agreed. The dispute is on record but not on the page.

The others can be seen by a careful reader of the receipt line:

- **A quoted number changed by what is written next to it.** The rules on text next to a value cover calculated values, not quoted ones. Emphasis or code marks, a backslash before a full stop, an invisible combining character or a minus sign next to a quoted `45` showed 4545, 45.45 or a negative number.
- **Scale words outside the list** (`mln`, `bln`, `pc`, `times`, `grand`), a scale word spelled with a look-alike letter, and a unit that is free text ("million dollars of fraud").
- **Numbers that are not digits**: "forty-seven", a Roman numeral, a number in another script.
- **A citation on an unrelated sentence**, as in the first test.
- **The split's own percentage quoted as a fact about the world.** The split rule can be quoted, and the assistant chooses the percentage.
- **A Receipts heading spelled with a look-alike letter**, above the real section.
- **A copy with two statements swapped, or with an added line that calls a function,** accepted as the second calculation.
- **The value can be learned before the second calculation is written.** Jarvis refuses a description that contains the claim's own value, and that refusal tells an assistant that guesses whether the guess was right.
- **Every step meant for the researcher can be made by the assistant**: approving a data file, approving a saved source, and making the choices final. The receipt then says the researcher approved it.

Five needed the researcher's approval, and what Jarvis showed at that moment was too little. For a saved source it shows the file's name, where the assistant says it came from and any warnings, not the text. A file the assistant wrote and saved under another name, text a browser never shows, a built page with its Receipts section cut off and an invented data file described as an audited filing were all approved that way. An address with `#` and a second address added after it is accepted for an approved source and printed on the receipt line.

Honest work the second test saw refused: a value and its recorded unit in brackets (`({{a}} users)`); a description that states a number in words or as a month name ("3 June", "as a percentage", "three decimal places"); a name with a digit in it (Q3, B2B, COVID-19) and a year in a heading; two people's plain programs that come out in the same form above the size treated as a one-line formula; a true count of zero; a second calculation whose fallback value equals the answer; and a quotation restated in a different order from its source.

What the two tests show together: closing the ways one tester found did not stop the next tester. The checks compare characters and program text. They do not know what a sentence means or whether two calculations were thought out separately, and in a chat with one assistant nothing outside that assistant takes part. Treat a receipt as a record of what was calculated and from what, which a person can check, not as proof against an assistant that is trying to mislead.
