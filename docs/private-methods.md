# Your own calculation methods

You can use calculation methods of your own and still install every new version of Jarvis unchanged. They lie in one folder outside the plugin, so an upgrade neither loses nor publishes them. Without this folder Jarvis has its own methods only, and nothing else changes.

**The code in the folder runs with your rights, like any program that you start.** Jarvis checks that it is the code that was reviewed. It does not put it in a sandbox. Never use code from somebody you would not run a program for.

## The folder

It is flat and lies outside the plugin and outside every folder that an app replaces, for example `C:\research\jarvis-methods`:

| File | What it is |
| --- | --- |
| `catalog.json` | The list of the methods, with the hash of every file |
| `<module>.py` | The code of a method: a description at the top and `evaluate(order, rows)` |
| `<name>.json` | Its settings, as in `analysis_method` |

Everything else in it is ignored, so tests, made-up data and a Git repository can lie there too.

`catalog.json` has the form of [`recipes/catalog.json`](../recipes/catalog.json). Every method has one more field, for its settings file:

```json
"recipe": {"file": "my-method.json", "sha256": "64 characters"}
```

`column_roles` has to list every setting that names a day of the observation, such as `entry_column` and `session_column`. A brief then cannot leave one out, and no holding period is missed.

`implementations` holds the SHA-256 of the code. All hashes are those of the text with LF line endings.

An event method whose periods carry their own costs declares `period_costs` in its settings, see [period returns with costs](study-path.md#period-returns-with-costs).

## Switch it on

1. Read every file in the folder.
2. Let Jarvis check the folder. This runs none of its code and changes nothing. From the folder of the plugin:

   ```powershell
   uv run --script server.py private-methods --folder C:\research\jarvis-methods
   ```

   Each method should show `"problem": null`. Copy `catalog_sha256`.
3. Set both variables for your Windows user, with your own values:

   ```powershell
   [Environment]::SetEnvironmentVariable('JARVIS_PRIVATE_METHODS', 'C:\research\jarvis-methods', 'User')
   [Environment]::SetEnvironmentVariable('JARVIS_PRIVATE_METHODS_SHA256', 'THE catalog_sha256', 'User')
   ```

   In Claude Desktop, fill in **Folder of your own methods** and **Fingerprint of your own methods** in the [settings of the extension](claude.md#settings-of-the-extension) instead.
4. Close Claude, ChatGPT and Cursor completely and open them again.
5. Run the command of step 2 without `--folder`. It should show `"in_use": true`.

The second variable is what makes a change visible. If any file changes, the hashes no longer fit and the code does not run until you have read it, corrected `catalog.json` and set the new value. Jarvis takes both values from the computer only. An `.env` file, a tool, a saved record or the current folder cannot set them.

## What stays the same

A method of your own follows every rule that a method of Jarvis follows: finance only, your approval of the exact design, the split, the freeze, the holdout, the grades, withdrawal and the archive. With `"status": "challenge"` it runs on synthetic data only, for the rows and also for a ledger and a marks file, and can never be validated. Without a typed specification its result stays exploratory, also with `"status": "approved"`.

Your code can use Python's own modules, `kit`, `lab` and the methods of the plugin. It cannot use another private method or a helper file, because nobody would have reviewed that with it.

**Review a new or changed method** with `prepare-recipe` as described in `docs/development.md` in the source checkout. The folder has to be a Git repository with a first commit. Correct `catalog.json` for the change and set the new `catalog_sha256`, but do not commit the change yet. Git runs in the folder for this, with the filters that its own `.git` settings name. The check command runs in a copy of the folder and finds the plugin there.

## When something is wrong

Nothing of the method runs then, and the refusal says why. The methods of Jarvis go on.

| Jarvis says | What to do |
| --- | --- |
| `... is not set. Both settings are needed` | Set the other variable too, or remove both |
| `catalog.json is not the one that ... names` | Read what changed. If you agree, set the new `catalog_sha256` |
| `... is not the version that was reviewed` | Put the old file back, or review the new one and correct `catalog.json` |
| `... is missing`, `the folder is missing or cannot be reached` | Put it back. If it is on another drive, connect that drive |
| `... also lies in the recipes folder of the plugin` | Take the copy out of the plugin. Two copies could differ |
| `... is already the name of a method of the plugin` | Give yours another name. It can never replace one of Jarvis |
| `the folder is a link to another one` | Name the real folder |
| `the folder is on a network drive or is written in a special way` | Keep the folder on this computer and give its plain path |
| `... names ..., and column_roles in catalog.json does not` | Add these names to `column_roles`, then set the new `catalog_sha256` |
| `Outside Jarvis's finance-only scope. This analysis method is not in the catalog`, or `Analysis method needs implementation`, for a method that you have | This program got neither variable. Set both, then close and open it again. Do not write the method anew |

**Results that you have stay.** Every study keeps a copy of the code that made it. While your folder is missing or changed, Jarvis checks an old result with that copy, and `jarvis_recall` says so (`replay.runtime` is `archived`). If there is no copy, the result stays on record and its evidence reads `unavailable`. If the stored copy was changed, the evidence reads `mismatch`. A result is never shown as verified without a check.

**Another version of a method needs its own approval.** What was drafted, approved, ordered, trained or frozen with one version of the code is refused with another, also after going back to an older version. The code is mostly `method_version`, or `method_changed` while `catalog.json` lists both, or that of a rule of the other version that the study does not meet, such as `inputs`. With the first version back it goes on where it was, unless the holdout of the same data was opened in between (`already_opened`).

**New splits wait.** A method can say that its observations last several days. Rows that cross the cutoff of a split must then be left out. While a private method cannot be read, Jarvis does not know its days and refuses new splits by date.

**Set the variables everywhere.** A program that does not get them does not know that these methods exist. It then leaves out only the holding periods that Jarvis knows itself, such as `entry_date` to `exit_date`. This holds for the account of a [custodian](custody.md) too. A study whose split missed a period is refused before it runs.

**Copies of the code.** The records folder keeps the code of every study, and the page of a recipe review shows it. Treat both, and every backup, as you treat the folder. If a study with a typed specification goes to an independent reviewer, the reviewer's packet holds the code too.

[Research jobs](research-jobs.md) use the methods of Jarvis only.

An [approved build](standing.md) covers the private methods too: with other private methods it is another build.

**See that two clients use the same.** Ask each for its memory settings. All of `running` has to agree: `version`, `runtime.sha256` with `status` `current` in both, and in `private_methods` the `status`, `catalog_sha256`, `usable` and `refused`. See [which code a client runs](study-path.md#which-code-a-client-runs).

## Upgrades

Install the new version of Jarvis as for everybody else. The folder and the two variables stay. Do not copy files into the `recipes` folder of the plugin.
