"""Evidence records: where every fact in a report comes from.

Each record answers: which source, which record, which exact field (a JSON
path that resolves in the saved raw response), what value, the record date and
how that date was established (date_basis), and when we retrieved it.

Three kinds of source:
    api            a live registry or search response (raw JSON saved under data/raw/)
    request        what the client submitted
    vendor_master  the client's existing vendor list (a snapshot, dated by file mtime)
"""
from datetime import datetime

from .caller import now_iso
from .privacy import mask_value


def to_iso_date(value):
    """Turn a provider date into YYYY-MM-DD when the format is known; otherwise return it unchanged.

    Providers disagree: Cashfree uses 2017-07-01, KnowYourGST and the GST portal use 01/07/2017.
    """
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return s


class EvidenceWriter:
    """Writes evidence rows to the store and returns their ids."""

    def __init__(self, store, cfg):
        self.s, self.cfg = store, cfg

    def _mask(self, field, value):
        """Mask personal identifiers (PAN, bank account, ...) before they are stored."""
        if value is not None and field in self.cfg["privacy"]["mask_fields"]:
            return mask_value(value)
        return value

    def from_api(self, job_id, claim, resp, value_and_path, record_ref, date_claim=None):
        """Evidence from a live API response.

        value_and_path: (value, json_path) as returned by the source adapter.
        date_claim:     (date_value, json_path) when the source states a date for this fact.
                        Without one, a live lookup is dated by its retrieval date, and
                        date_basis says so (config: sources.kyb.live_lookup_dates_record).
        """
        value, path = value_and_path
        if date_claim:
            record_date, basis = to_iso_date(date_claim[0]), f"source field {date_claim[1]}"
        elif not getattr(resp, "live", True):
            record_date, basis = None, "the provider does not say whether this is a live record or its own stored copy"
        elif self.cfg["sources"]["kyb"].get("live_lookup_dates_record"):
            record_date, basis = resp.retrieved_at[:10], "live registry lookup: record as it stood at retrieval"
        else:
            record_date, basis = None, "source gives no record date"
        return self.s.add_evidence(job_id, claim=claim, value=value, source=resp.source, record_ref=record_ref,
                                   field=path, record_date=record_date, date_basis=basis,
                                   retrieved_at=resp.retrieved_at, raw_ref=resp.raw_ref)

    def from_request(self, job_id, claim, value, field):
        """Evidence for a value the client submitted (the other side of every comparison)."""
        return self.s.add_evidence(job_id, claim=claim, value=self._mask(field, value), source="request",
                                   field=f"vendor.{field}", date_basis="submitted with request",
                                   retrieved_at=now_iso())

    def from_master(self, job_id, claim, value, meta, index, field, vendor_id):
        """Evidence from one row of the vendor master snapshot."""
        return self.s.add_evidence(job_id, claim=claim, value=self._mask(field, value), source="vendor_master",
                                   record_ref=vendor_id, field=f"[{index}].{field}", record_date=meta["mtime"][:10],
                                   date_basis=f"vendor master snapshot modified {meta['mtime']}",
                                   retrieved_at=now_iso(), raw_ref=meta["path"])
