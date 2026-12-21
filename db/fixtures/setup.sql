-- 専用 DB の初期状態。別事業は同じ仕事 ID で用意し、主体には閲覧を許可しない。
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'strait_lab' THEN RAISE EXCEPTION 'local lab only'; END IF;
END $$;
INSERT INTO strait.businesses VALUES (:'business','架空の比較用事業'),(:'other','架空の別事業');
INSERT INTO strait.works (business_id,purpose,work_id,objective)
    SELECT business_id,'sales',:'work','予約案内の比較' FROM strait.businesses;
INSERT INTO strait.work_grants VALUES
    (:'web',:'business','sales',:'work','web','read_work'),
    (:'web',:'business','sales',:'work','web','save_draft'),
    (:'mcp',:'business','sales',:'work','mcp','read_work');
COMMIT;
