# Vendor Clearance

## Problem
Small contractors and manufacturers collect a GST certificate, PAN and cancelled cheque from each new vendor. Public vendor forms from Sabari Constructions, Ahluwalia Contracts and Sobha ask for these documents. In smaller firms, we expect someone checks them by hand: look up the GSTIN, compare names by eye, and file the papers in email. We will confirm this in week 1.

Mistakes are expensive. In a 2026 Pune case, an employee allegedly kept real vendor names but changed their bank accounts, in a fraud of Rs 2.45 crore.

Verification products such as Refrens and AuthBridge already exist. Our bet is that small firms want something simpler: upload the documents, get a clear answer with reasons, and let a person approve it.

## Users
- Primary: the accounts or purchase person at a small contractor or manufacturer
- Secondary: the owner who approves payments
- Test users: BITS club and fest teams

We have not interviewed users yet. That is our first task.

## Solution (MVP)
1. The user uploads a GST certificate and a cancelled cheque.
2. Claude copies the details into a form. The user checks every field.
3. The app checks GSTIN format, live GST status, legal name, the name on the cheque, and duplicates.
4. If a known vendor's bank account has changed, the app holds it for review.
5. The result is CLEARED, REJECTED, HELD FOR REVIEW or CANNOT VERIFY, with the source of each fact.
6. A named reviewer approves. The record is kept for future checks.

## Out of scope
- Making payments
- Proving who owns a bank account
- Company registry (CIN) checks
- News screening of directors
- Price comparison and vendor ratings
- Mobile app and multi-user login

## How it works
Stack: Python, SQLite, plain HTML and JavaScript, the KnowYourGST API and the Claude API. It runs on the user's own computer.

**Where Claude fits in.** Claude reads photos and PDFs of documents, which come in many layouts. It only copies text. If a field is unclear, it leaves it blank. Fixed rules make the decision, so the same evidence always gives the same answer.

**Starting point.** We are extending our ContextCon 05 hackathon project (November 2026). It already had the rule engine, live GST lookup, approvals and web console. For this project we have added first versions of document reading, the cheque name check and the bank change check. They pass automated tests but have not been tried on real documents.

**Data.** GST records come from KnowYourGST. Documents come from volunteers, with permission. Code: github.com/dakshsinghal45/Macrosoft

## Milestones (week by week)
Team: Daksh Singhal and Utkarsh Patil, 6 hours a week each. Deadline: Spring 2027 showcase.

- Week 1: Contact 10 small firms and interview 3. Agree on an open-source licence.
- Week 2: Collect 20 sample documents. Renew GST API access. Cut scope based on the interviews.
- Week 3: Measure Claude's reading on the samples and fix errors.
- Week 4: Test the bank checks on real cases. Simplify the form.
- Week 5: Watch 2 people use it. Fix what confuses them.
- Week 6: Pilot with 1 small firm and 2 campus teams.
- Week 7: Fix what the pilot shows.
- Week 8: Measure results, write the user guide, prepare the demo.

## Success metrics
- At least 95% of fields read correctly on the 20 samples
- At least 15 real vendors checked in the pilot
- No vendor marked CLEARED that a careful manual check would reject
- Median time under 3 minutes per vendor, against a manual check timed in week 1
- At least 2 of the 3 pilot teams want to keep using it

## Risks and open questions
- **Low demand.** Small firms may not care enough to change. If fewer than 2 of 3 interviews show a real need, we change the user group before building more.
- **Vendors without GST.** Unregistered vendors can only get CANNOT VERIFY. If they are over half of the vendors we see, we change the scope.
- **A cheque is weak proof.** It shows only what the vendor sent, and the app says so. Confirming ownership needs a bank check, which is out of scope.
- **Misread documents.** A wrong digit could reject a good vendor. The app tests the GSTIN check digit and asks the user to confirm.
- **Private data.** Documents go to the Claude API for reading. We ask permission first, do not store the files, and mask bank numbers when a case closes.
- **API access.** Our GST trial has a call limit. Can we afford a paid plan, or is there a cheaper provider?
