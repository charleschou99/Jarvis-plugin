BEGIN TRANSACTION;
CREATE TABLE interpretations (seq INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL);
INSERT INTO "interpretations" VALUES(1,'old-conclusion','{"conclusion":"promising","evidence_sha256":"9fe4a31d7610f41eea17439332f407378df197e6f11cd5e97ea68adbb3daeade","operation_id":"old-conclusion","rationale":"Variant B converted more often.","recorded_at":"2026-12-23T16:28:12.724217+00:00","revisit":"A second experiment.","run_id":"0f372ddd67c440e0be70288c15bf1661"}');
COMMIT;
