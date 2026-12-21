BEGIN;

ALTER TABLE strait.draft_receipts
    DROP CONSTRAINT draft_receipts_purpose_check,
    ADD CONSTRAINT draft_receipts_purpose_check
        CHECK (purpose IN ('sales', 'acquisition', 'client_operations'));

COMMIT;
