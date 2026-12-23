# Architecture

Vendor Clearance Agent. Drawn from the code: `main.py`, `vc/`, `config.toml`.

## 1. System overview

```mermaid
flowchart TB
    DOCS["GST certificate,<br/>cancelled cheque"] --> READ["vc/documents.py<br/>Claude copies the text"]
    READ -->|"person checks<br/>every field"| REQ
    REQ["Request JSON<br/>vendor or vendors[]"] --> CLI

    subgraph CLI["main.py (CLI)"]
        RUN["run"]
        RES["resume"]
        APPR["pending / approve / reject"]
        EXE["execute"]
        REP["report / jobs"]
    end

    CFG[("config.toml<br/>limits, costs, thresholds,<br/>required checks, reviewers<br/>sha256 = policy version")]

    WEBUI["Reviewer console (browser)<br/>web/ + vc/web.py, localhost"] -->|"approve / execute / close<br/>(same code as the CLI)"| ACT
    WEBUI -->|"run / resume / kill<br/>real main.py processes"| CLI
    STORE -.->|"read: jobs, steps, evidence,<br/>ledger, actions"| WEBUI
    RUN --> INTAKE["vc/intake.py<br/>validate rows, normalise IDs,<br/>job_id = hash of payload"]
    INTAKE -->|"batch + every row saved<br/>before processing"| STORE

    RUN --> PIPE
    RES --> PIPE

    subgraph PIPE["vc/pipeline.py runs vc/steps/: 9 recorded steps per job"]
        direction TB
        S1["1 input_check"] --> S2["2 duplicate"] --> S3["3 registry.gst"] --> S4["4 registry.cin"] --> S5["5 checks"] --> S6["6 lookalike"] --> S7["7 screening"] --> S8["8 verdict"] --> S9["9 propose"]
    end

    PIPE <--> MATCH["vc/match.py<br/>GSTIN check digit, PAN/CIN format,<br/>name normalise + score"]
    PIPE --> EVW["vc/evidence.py<br/>source, field, record date,<br/>retrieval time"]
    EVW --> STORE
    PIPE --> KYB["vc/sources/kyb.py<br/>routes GST and CIN to the<br/>provider set in config"]
    KYB --> KYG["knowyourgst.py<br/>(live GST)"]
    KYB -.-> CF["cashfree.py<br/>(optional)"]
    PIPE --> CRUST["vc/sources/crustdata.py<br/>news search + article fetch"]
    PIPE <--> MASTER[("data/vendor_master.json<br/>existing vendors")]

    KYG --> CALLER
    CF -.-> CALLER
    CRUST --> CALLER
    subgraph CALLER["vc/caller.py: every external call"]
        direction TB
        B1["budget check<br/>before each attempt"] --> B2["HTTP + retries,<br/>typed errors"] --> B3["response cache +<br/>cost ledger row<br/>(one transaction)"]
    end
    CALLER -->|HTTPS| GSTAPI["KnowYourGST<br/>(live GST registry)"]
    CLI --> LOG[("data/logs/run.log<br/>every progress line")]
    CALLER -->|HTTPS| CDAPI["Crustdata API"]

    PIPE -->|"steps, evidence,<br/>proposed actions"| STORE
    CALLER --> STORE
    CALLER --> RAW[("data/raw/<br/>raw responses")]

    subgraph STORE["vc/store.py: SQLite data/clearance.db"]
        T1["batches"]
        T2["jobs"]
        T3["steps"]
        T4["evidence"]
        T5["responses"]
        T6["cost_ledger"]
        T7["actions"]
    end

    APPR --> ACT
    EXE --> ACT
    RES --> ACT
    ACT["vc/actions.py<br/>reviewer + payload hash,<br/>dependencies, leases,<br/>exactly-once executor"] <--> STORE
    ACT -->|"file lock,<br/>duplicate recheck"| MASTER
    ACT --> PAY["vc/payout.py<br/>lookup first, then create"]
    PAY --> OUTBOX
    PAY -.->|"test mode only<br/>rzp_test_ keys"| RZP["RazorpayX<br/>contacts, fund accounts"]
    ACT --> OUTBOX[("data/outbox/<br/>emails for teammates")]

    REP --> REPORT["vc/report.py<br/>sourced report"] --> PRIV["vc/privacy.py<br/>mask PAN, bank, IFSC,<br/>phone, Aadhaar"] --> REPORTS[("data/reports/")]
    STORE --> REPORT

    CFG -.-> PIPE
    CFG -.-> CALLER
    CFG -.-> ACT
```

## 2. One vendor job

News screening, payouts and CIN lookup are drawn because the code exists, but they are off in the shipped `config.toml`.

```mermaid
flowchart TD
    A["1 Intake: row complete?<br/>GSTIN check digit, PAN, CIN format"] -->|malformed ID| R1["REJECTED<br/>no API spend"]
    A -->|ID missing| U1["UNKNOWN"]
    A --> B["2 Duplicates: GSTIN, CIN, bank account<br/>vs vendor master and other jobs"]
    B -->|"hit, or known vendor<br/>with a new bank account"| H1["HOLD"]
    B -->|no master file| U2["UNKNOWN"]
    B --> C["3 GST lookup (live)"]
    C -->|not found| F1["FAIL"]
    C -->|outage or bad key| U3["UNKNOWN"]
    C --> D["4 CIN lookup<br/>only if CIN submitted"]
    D --> E["5 Checks: legal name, GST status,<br/>PAN consistency, CIN link and status"]
    E -->|"trade-name-only match,<br/>or cheque name differs"| H2["HOLD"]
    E --> G["6 Lookalikes: similar name,<br/>different GSTIN and PAN"]
    G -->|hit| H3["HOLD"]
    G --> S["7 Screening: directors or proprietor,<br/>news sources only, dated passage"]
    S -->|adverse news + second identifier| H4["HOLD"]
    S -->|name-only match, or search failed| U4["UNKNOWN"]
    S --> V{"8 Verdict<br/>FAIL > HOLD > UNKNOWN<br/>all required checks PASS or NA"}
    V --> CL["CLEARED"]
    V --> RJ["REJECTED"]
    V --> HR["HELD_FOR_REVIEW"]
    V --> CV["CANNOT_VERIFY"]
    CL --> P1["9 Propose ACTIVATE_VENDOR, then<br/>ADD_PAYOUT_ACCOUNT (if bank + IFSC)<br/>and SEND_ONBOARDING_EMAIL"]
    RJ --> P2["9 Propose SEND_REJECTION_EMAIL"]
    HR --> NR["Job NEEDS_REVIEW<br/>no action proposed"]
    CV --> NR
```

Every finding (PASS, NA, FAIL, HOLD, UNKNOWN) carries evidence rows: source, record id, exact JSON path, record date with its basis, retrieval time.

## 3. Approval and exactly-once execution

```mermaid
stateDiagram-v2
    [*] --> PENDING: propose (unique vendor-level key)
    PENDING --> APPROVED: approve --by reviewer --hash payload
    PENDING --> REJECTED: reject --by reviewer --hash payload
    APPROVED --> EXECUTING: executor claims lease
    EXECUTING --> DONE: action ran (outbox file / vendor master row)
    EXECUTING --> FAILED: payload changed after approval,<br/>duplicate at activation, error
    EXECUTING --> EXECUTING: lease expired after kill,<br/>resume re-claims, target checked first
    PENDING --> BLOCKED: dependency REJECTED / FAILED
    APPROVED --> BLOCKED: dependency REJECTED / FAILED
    DONE --> [*]
    FAILED --> [*]
    REJECTED --> [*]
    BLOCKED --> [*]
```

The onboarding email and the payout account depend on activation, so neither can happen first. If activation is rejected or fails, both become BLOCKED and the job closes. The payout looks up its RazorpayX contact (reference_id = action key) and fund account before creating either, so a lost reply or a kill mid-call never creates a duplicate.

## 4. Kill and restart

| What is killed | What survives | What `python3 main.py resume` does |
|---|---|---|
| Between vendors | Whole batch and every row (saved before processing) | Picks up jobs still NEW or RUNNING |
| Mid-step | Steps marked DONE | Skips DONE steps ("already done, skipped" in the log), reruns the open one |
| After an API response, before the step finished | Cached response and its ledger row (one transaction) | Reuses the cache, so the lookup is not billed twice |
| During an action | Action row with owner and lease | Waits for the lease to expire, re-claims, checks the target (outbox file, master row) before acting |
| Config changed between runs | Cached responses | Re-runs decision steps under the new policy version, no new API spend |

Limits: `config.toml [limits]` sets time and cost per job. Budget is checked before every attempt; timeouts are billed at full cost; over budget stops the job and the remaining checks become UNKNOWN.
