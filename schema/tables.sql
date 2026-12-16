CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    release TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL
);
CREATE TABLE records (
    uprn TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id),
    record_type TEXT NOT NULL,
    record_id TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE transaction_uprns (
    transaction_id TEXT NOT NULL,
    uprn TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id)
);
CREATE TABLE transaction_inspire (
    transaction_id TEXT NOT NULL,
    inspire_id TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id)
);
CREATE TABLE transactions (
    transaction_id TEXT NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id),
    data TEXT NOT NULL
);
