BEGIN IMMEDIATE;
CREATE TABLE effects (
    operation INTEGER PRIMARY KEY,
    run INTEGER NOT NULL,
    batch TEXT NOT NULL,
    child INTEGER NOT NULL,
    step TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    budget INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND budget),
    kind TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','unknown','waiting','quarantined','ready','no_effect')),
    reason TEXT,
    UNIQUE(run,batch,child,step,attempt),
    FOREIGN KEY(run,operation) REFERENCES commands(run,id)
) STRICT;
CREATE TABLE observed_ids (
    operation INTEGER NOT NULL REFERENCES effects(operation),
    external TEXT NOT NULL,
    PRIMARY KEY(operation,external)
) STRICT;
CREATE INDEX lookup_external ON observed_ids(external);
PRAGMA user_version=2;
COMMIT;
