"""The nine steps of one vendor job, one module each.

Order (run by vc/pipeline.py):
    1 input_check  row complete? GSTIN check digit, PAN and CIN format
    2 duplicate    same GSTIN / CIN / bank account in the vendor master or another job
    3 registry.gst live GST registry record            (data step: returns a record, not findings)
    4 registry.cin live company registry record        (data step)
    5 checks       legal name, GST status, PAN consistency, CIN link and status
    6 lookalike    similar names in the vendor master that are different entities
    7 screening    adverse news on directors or the proprietor
    8 verdict      combine every finding into one verdict
    9 propose      queue irreversible actions for a person to approve

Every step function takes the Pipeline as its first argument `p`, which gives it:
    p.s      the Store (SQLite)          p.cfg    the loaded config.toml
    p.ev     the EvidenceWriter          p.kyb    registry sources (GST, CIN)
    p.crust  Crustdata (news search)
Steps return plain JSON-serialisable values, because results are saved in the
steps table and replayed after a restart.
"""
