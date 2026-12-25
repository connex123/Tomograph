BEGIN IMMEDIATE;
CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    deployment TEXT NOT NULL,
    name TEXT NOT NULL,
    policy BLOB NOT NULL,
    generation INTEGER NOT NULL CHECK (generation > 0),
    UNIQUE (deployment, name)
) STRICT;
CREATE TABLE commands (
    id INTEGER PRIMARY KEY,
    run INTEGER NOT NULL REFERENCES runs(id),
    request TEXT NOT NULL,
    digest BLOB NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('pending','dispatching','completed')),
    reply BLOB,
    CHECK ((state = 'completed') = (reply IS NOT NULL)),
    UNIQUE (run, request),
    UNIQUE (run, id)
) STRICT;
CREATE TABLE outbox (
    run INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    operation INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY(run, seq),
    UNIQUE(run, operation, kind),
    FOREIGN KEY(run, operation) REFERENCES commands(run, id)
) STRICT;
PRAGMA user_version = 1;
COMMIT;
