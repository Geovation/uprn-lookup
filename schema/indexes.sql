CREATE INDEX records_uprn ON records(uprn);
CREATE INDEX transaction_uprns_uprn ON transaction_uprns(uprn);
CREATE INDEX transaction_inspire_id ON transaction_inspire(transaction_id);
CREATE INDEX transactions_id ON transactions(transaction_id);
