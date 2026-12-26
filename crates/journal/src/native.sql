BEGIN IMMEDIATE;
CREATE TABLE native_events (
    run INTEGER NOT NULL REFERENCES runs(id),
    seq INTEGER NOT NULL CHECK (seq BETWEEN 1 AND 1024),
    generation INTEGER NOT NULL CHECK (generation > 0),
    record BLOB NOT NULL CHECK (length(record) BETWEEN 1 AND 16384),
    PRIMARY KEY (run, seq)
) STRICT, WITHOUT ROWID;
PRAGMA user_version = 3;
COMMIT;
