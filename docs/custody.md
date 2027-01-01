# Registering data, and a holdout that Jarvis cannot open

Jarvis shows no held-out row before a design is frozen. But the file lies where your Windows account can read it, and every program you start can read it too. So each result says that its holdout was **not technically enforced**. This guide moves the later rows to a second Windows account, the custodian. Your usual account then gets them only after a person has signed for one frozen design.

You run these commands yourself. Jarvis creates no account and changes no permission. It takes about 20 minutes once.

## Register a file

This part works without a custodian.

1. Choose one folder for data files and set its full path as `JARVIS_IMPORT_DIR`. `JARVIS_DATASETS_FILE` names the list of datasets. Restart Jarvis.
2. Put the CSV into the folder. It must be UTF-8 with commas, up to 64 MiB, without links or network drives.
3. Ask Jarvis to register it with `jarvis_register_dataset`:

```json
{"dataset_id": "events-2027-01", "source": "Vendor and export", "version": "2027-01-15", "asset_class": "listed-options",
 "date_column": "exit_date", "by": "YOUR NAME", "request": "Idea 7, first test"}
```

`date_column` is the last day of each observation, as `YYYY-MM-DD`. `asset_class` is one of the names in the [README](../README.md#register-study-snapshots). Optional are `kind`, `evidence`, `collection`, `data_class`, `replaces` and `custody`.

Jarvis checks the table and either adds one entry or lists every problem. It counts rows and never quotes one. It names the first rows that are wrong. Row 1 is the first one below the column names, and blank lines do not count. It refuses, among others, invalid dates, two rows for one observation, rows that do not say which observation they are, formulas, and cells such as `nan`, `inf` or `#N/A` where a number belongs. An entry is never changed or removed.

- **The same data under another name** is refused with the earlier name, also after rows or columns were reordered, renamed, or columns were added. A file that only shares observations is registered with a note. Rows of the same instruments and dates with only one or two numbers count as shared observations too.
- **To divide the same data later, or after correcting an error,** register it again with a new ID and `"replaces": "EARLIER_ID"`. That works while the earlier entry was used for nothing but a split and training, and never for data of a custodian. [When to do this](study-path.md#a-later-cutoff-or-a-corrected-file).
- **A long packet.** The answer says if the packets of this dataset will be long for a chat, and that they can be written as one file into this folder.
- **Data of which a custodian keeps the later rows** is refused when the new file has rows of it and also later ones, because it could show them.
- **A revised file from the vendor** is a new version: a new ID, a new version text and `"replaces": "EARLIER_ID"`. Keep the earlier file. If it was overwritten, nobody can show that the new one is a revision, and Jarvis refuses.
- **What is recorded:** time, person, request, file hash, client, and that no row was shown. It stands beside the list, in the file with the ending `.log.sqlite3`. Jarvis only adds to it. Another program of your account could still change the file, so back it up. An entry that you write into the list by hand has no such record.

## Set up the custodian

### Step 1. Create the account

Open PowerShell with **Run as administrator**. Choose a password that you give to no program.

```powershell
net user jarvis-custodian * /add
```

### Step 2. Create the folders and permissions

Stay in the administrator window. The commands use the current account's Windows ID for Jarvis. If Jarvis runs as another user, replace the first line with `$me = "DOMAIN\username"` for that user. Use a new folder because an existing owner can change its permissions. Run the whole block together. It sets permissions separately on each new folder and checks the saved rules. Stop if any command fails.

```powershell
$me = "*" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$keeper = "$env:COMPUTERNAME\jarvis-custodian"
$base = "C:\JarvisCustody"
& {
    $ErrorActionPreference = "Stop"
    function Get-JarvisSid($account) {
        if ($account.StartsWith("*")) { return [Security.Principal.SecurityIdentifier]::new($account.Substring(1)) }
        return ([Security.Principal.NTAccount]$account).Translate([Security.Principal.SecurityIdentifier])
    }
    function Grant-JarvisAccess($who, $rights, $inherit = "ObjectInherit,ContainerInherit", $scope = "None") {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($who, $rights, $inherit, $scope, "Allow"))
    }

    $reader = Get-JarvisSid $me
    $custodian = Get-JarvisSid $keeper
    if ($reader -eq $custodian) { throw "Jarvis and the custodian need separate accounts." }
    if (Test-Path -LiteralPath $base) { throw "The custody folder already exists. Stop here." }
    $root = New-Item -ItemType Directory -Path $base

    # Protect each child before restricting its parent.
    foreach ($name in "program", "incoming", "vault", "inbox", ".") {
        $folder = if ($name -eq ".") { $root } else { New-Item -ItemType Directory -Path "$base\$name" }
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        Grant-JarvisAccess (Get-JarvisSid "*S-1-5-32-544") FullControl
        Grant-JarvisAccess (Get-JarvisSid "*S-1-5-18") FullControl
        switch ($name) {
            "." {
                Grant-JarvisAccess $custodian ReadAndExecute
                Grant-JarvisAccess $reader ReadAndExecute None
            }
            "program"  { Grant-JarvisAccess $custodian ReadAndExecute }
            "incoming" { Grant-JarvisAccess $custodian Modify }
            "vault" {
                Grant-JarvisAccess $custodian FullControl
                # Read the owner and attributes of each vault file, without reading the rows.
                Grant-JarvisAccess $reader "ReadPermissions,ReadAttributes,Synchronize"
            }
            "inbox" {
                Grant-JarvisAccess $custodian Modify
                Grant-JarvisAccess $reader ReadAndExecute
                Grant-JarvisAccess $reader CreateFiles None
                Grant-JarvisAccess (Get-JarvisSid "*S-1-3-0") FullControl "ObjectInherit,ContainerInherit" InheritOnly
            }
        }
        $expected = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
        if ($PSVersionTable.PSEdition -eq "Desktop") {
            $folder.SetAccessControl($acl)
        } else {
            [IO.FileSystemAclExtensions]::SetAccessControl($folder, $acl)
        }
        $saved = [Security.AccessControl.DirectorySecurity]::new($folder.FullName, "Access")
        $actual = $saved.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
        $fields = "IdentityReference", "FileSystemRights", "AccessControlType", "InheritanceFlags", "PropagationFlags", "IsInherited"
        # Compare individual rules, since the collections themselves do not expose the rule fields.
        if (-not $saved.AreAccessRulesProtected -or (Compare-Object @($expected) @($actual) -Property $fields)) {
            throw "The permissions on $($folder.FullName) differ from the request. Stop here."
        }
    }
}
```

The vault grants only `ReadPermissions,ReadAttributes,Synchronize` to the usual account. These rights correspond to the Windows flags `(RC,RA,S)`.

`(RC,RA,S)` lets your usual account see that a vault file is there and whose it is. It cannot read it. Without this Jarvis cannot show that the vault is closed, and says so. In the inbox your usual account can add files and change its own, and it can only read those of the custodian. Otherwise a program could rewrite the receipt or the record of a release, and Jarvis would again say "not technically enforced".

### Step 3. Give the custodian its own program and key

The custodian must not run code that your usual account can change. Copy the program and Python in the same administrator window. Replace the first path with your Jarvis checkout.

```powershell
$plugin = "C:\path\to\Jarvis-plugin"
$python = python -c "import sys; print(sys.base_prefix)"
robocopy "$plugin\kit" "$base\program\kit" *.py *.json /E
robocopy "$plugin\recipes" "$base\program\recipes" *.py *.json /E
robocopy "$python" "$base\program\python" /E
```

Repeat the first two copies after each update of Jarvis.

Now open a window of the custodian. All later steps marked **custodian** happen there.

```powershell
runas /user:jarvis-custodian "powershell -NoExit -Command cd C:\JarvisCustody\program"
```

**Custodian:** make the key that signs a release, with a passphrase, and put its public half on the list of the vault.

```powershell
New-Item -ItemType Directory -Force "$HOME\.ssh" | Out-Null
ssh-keygen -t ed25519 -f "$HOME\.ssh\holdout-key"
"holdout " + (Get-Content "$HOME\.ssh\holdout-key.pub") | Set-Content -Encoding ascii C:\JarvisCustody\vault\signers
```

If somebody else should decide, put the public half of their key into `signers` instead. They sign on their own computer.

### Step 4. Divide a file and register the training part

Get the original file as the custodian, into `C:\JarvisCustody\incoming`. A file that your usual account downloaded was in reach, and no later step can undo that. Delete such copies at least.

**Custodian:**

```powershell
.\python\python.exe -E -s -B -m kit.custody split C:\JarvisCustody\incoming\events.csv --date-column exit_date --training-through 2024-12-31 --vault C:\JarvisCustody\vault
```

Add `--entry-column NAME` when the start of the holding period is in a column with another name than `entry_date`, `entry_at`, `window_start` or `outcome_start`. Rows that are open across the cutoff go to neither side. If you divide by another day than the last one, such as the decision, a row whose result comes after the cutoff goes to neither side as well. For a revised file of the same data add `--replaces ID`.

The command prints the ID and `receipt_sha256`. Note both. The inbox now holds `ID.csv` with the training rows and `ID.csv.custody.json` with counts and hashes. Do not copy or edit them.

In your usual account set `JARVIS_IMPORT_DIR` to `C:\JarvisCustody\inbox`, restart Jarvis, and register `ID.csv` with `"custody": true`. Split it with the same date column and cutoff.

**Check that it worked**, in a normal window of your usual account, not as administrator:

```powershell
Get-Content C:\JarvisCustody\vault\ID\holdout.csv
python -B -m kit.custody status DATASET_ID
```

The first command must end with an access error. The second runs in the Jarvis folder with `JARVIS_DATASETS_FILE` set and must say `"enforced": true`. If not, its `statement` says what is missing. Compare the field `custody` of the entry in the list of datasets with the `receipt_sha256` you noted.

### Step 5. Sign and release

When you freeze a training run, Jarvis writes `ID.freeze.json` into the inbox and opens nothing.

**Custodian:** copy the request into the vault, read it there, sign it and release. Replace `ID`.

```powershell
$id = "ID"
Copy-Item "C:\JarvisCustody\inbox\${id}.freeze.json" "C:\JarvisCustody\vault\${id}.freeze.json"
Get-Content "C:\JarvisCustody\vault\${id}.freeze.json"
```

Compare `design_sha256` with the design you approved. If it differs, stop here. Nothing was opened.

```powershell
ssh-keygen -Y sign -f "$HOME\.ssh\holdout-key" -n jarvis-custody-release-v1 "C:\JarvisCustody\vault\${id}.freeze.json"
.\python\python.exe -E -s -B -m kit.custody release "C:\JarvisCustody\vault\${id}\receipt.json" "C:\JarvisCustody\vault\${id}.freeze.json" --inbox C:\JarvisCustody\inbox
```

Let Jarvis check the study again and freeze again. It checks the rows against the receipt and opens them for this design only. Only now can it read them. If that shows a new warning, it says so and opens nothing until you accept that one too. Another design is refused for good, also if the files in the inbox are deleted. If a command stopped halfway, repeat it exactly.

Back up `C:\JarvisCustody\vault` as an administrator. The held-out rows and the memory of what was released are only there. A backup from before a release has forgotten it, so never put one back without checking.

### Undo it

This deletes the held-out rows. Save the original files first. In a PowerShell window as administrator:

```powershell
Remove-Item -Recurse -Force C:\JarvisCustody
net user jarvis-custodian /delete
```

Then remove the profile of the account under **Settings → System → About → Advanced system settings → User Profiles**, and set `JARVIS_IMPORT_DIR` to another folder. Datasets that were released before keep their results. Sealed ones can no longer be opened. Their entries stay in the list.

## What it proves

| Statement | Why |
|---|---|
| Your usual account could not open the rows just now | Jarvis tried. The file is there, has the recorded size, belongs to another account, and Windows refused reading it, changing its permissions and taking it over. Windows also refused to let your account change the receipt |
| The rows are those from the day of the division | Their hash is in the receipt, and the hash of the receipt is in the registry and in the recorded split |
| One design was fixed before the rows left | The vault keeps the signed request before the first row is copied, and refuses every other request |
| A person decided | The signature comes from a key on the vault's list. Jarvis does not have it |

If any of this cannot be shown, Jarvis says "not technically enforced" with the reason. A file that is missing, locked by another program or owned by your own account is never called enforced.

## What it does not protect against

- **Administrator rights.** An administrator can open every file, and so can every program that you start as administrator. If your usual account may become administrator after a prompt, do not confirm a prompt from Jarvis or an assistant.
- **What a person knows.** Whoever saw the original file, a chart or the news of those years knows the past.
- **What an AI knows.** A model may have learned about that time in its training. Only observations from after the approval of the design are free of that.
- **Other copies.** Downloads, mails, backups and other accounts are not searched. The status covers the vault file and nothing else.
- **A signature without reading.** The custodian checks that the request is whole, signed and for this receipt. It cannot see whether the design is good, or whether the hash in the request is the design you read. That comparison is yours.
- **One person in both roles.** Two accounts of one person stop programs and accidents, not that person.
- **Guesses.** The receipt has hashes of whole tables. Someone who knows every held-out value except a few could test guesses against them.
- **A changed Jarvis.** A program of your usual account can write anything into its own records. The vault and its signed requests stay as they are, so compare with them when it matters.

## On other systems

The same commands work on Linux and macOS with a second account. The custodian owns the vault with mode `711`, and the inbox is a folder that both accounts can write to. Jarvis cannot tell a mounted network folder from a local one there.
