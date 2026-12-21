-- save_draft へ切り替えた後は、確認済みの原稿と版だけを使う。
-- 競合時には予約を含む文全体を取り消し、閲覧権限の再確認からやり直す。
WITH created AS (
    INSERT INTO strait.artifacts (business_id,purpose,work_id,artifact_id,kind)
    SELECT $1::uuid, 'sales', $2::uuid, $3::uuid, 'proposal' WHERE $4::integer = 1
), saved AS (
    INSERT INTO strait.artifact_revisions
        (business_id,purpose,work_id,artifact_id,revision,run_id,content)
    VALUES ($1,'sales',$2,$3,$4,$5::uuid,$6::jsonb)
), cited AS (
    INSERT INTO strait.artifact_sources
        (business_id,purpose,work_id,artifact_id,artifact_revision,run_id,source_id,source_revision)
    SELECT $1,'sales',$2,$3,$4,$5,source_id,revision
    FROM jsonb_to_recordset($6->'source_versions') AS refs(source_id uuid,revision integer)
)
INSERT INTO strait.draft_receipts
    (business_id,actor_id,request_id,purpose,work_id,artifact_id,revision)
VALUES ($1,strait.current_actor_id(),$7::uuid,'sales',$2,$3,$4)
