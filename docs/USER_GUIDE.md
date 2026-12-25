# User guide

For the person who checks a new vendor before the first payment. Setup is in the [README](../README.md).

## Check a vendor
1. Ask the vendor for a GST certificate and a cancelled cheque. Tell them the documents are read by an AI service, and get their agreement.
2. Start the app with `python3 main.py serve` and open http://127.0.0.1:8765/console.
3. Click **+ New request**, then **Read GST certificate** and **Read cancelled cheque**.
4. Compare every field with the paper. Pay most attention to the account number and IFSC, because no check can prove that Claude read them correctly.
5. Click **Run clearance**.

You can also type the fields yourself. The app then needs no documents.

## What the answer means

| Answer | What it means | What to do |
|---|---|---|
| CLEARED | Every check passed | Read the reasons, then approve |
| REJECTED | The GST record contradicts what was sent | Check for a typing mistake first, then ask the vendor |
| HELD FOR REVIEW | Something needs a person, such as a different name on the cheque or a changed bank account | Follow the reason shown |
| CANNOT VERIFY | A fact is missing, or the GST service did not answer | Add what is missing, or use Re-check later |

CLEARED does not prove that the vendor owns the bank account. The cheque shows only what they sent you.

## If a known vendor's bank account has changed
Treat it as possible fraud until you have confirmed it.

1. Call the vendor on a number you **already had**. Do not use a number from the message that announced the change.
2. Ask them to read out the last four digits of the new account.
3. If it is correct, save it and say how you confirmed it:

   `python3 main.py accept-bank-change <job_id> --by NAME --note "Called Mr X on the number from our March bill"`

4. If it is not correct, close the job with `python3 main.py close <job_id> --by NAME --note "..."` and do not pay.

## Vendors without GST
The app can only answer CANNOT VERIFY. Use your usual check for them.

## What is kept
- The app does not save the uploaded documents. They are sent to the Claude API to be read.
- When a case closes, its PAN, bank account and IFSC are masked and the GST responses are deleted.
- The vendor list keeps the last four digits of the account and a one-way code used to spot changes.
- Run `python3 main.py purge` once a month. It closes cases nobody decided within 30 days.
