"""Read and validate publisher CSV files."""

import csv
import json

from .common import valid_uprn


SOURCES = {
    "os_open_uprn",
    "ons_nsul",
    "epc",
    "os_linked_usrn",
    "os_linked_building_toid",
    "os_linked_road_toid",
    "hmlr_uprn",
    "hmlr_inspire",
    "hmlr_price_paid",
    "bduk_omr",
}

BDUK_FIELDS = (
    "BDUK_RECOGNISED_PREMISES", "COUNTRY", "LOT_ID", "LOT_NAME",
    "SUBSIDY_CONTROL_STATUS", "CURRENT_GIGABIT", "FUTURE_GIGABIT",
    "LOCAL_AUTHORITY_DISTRICT_ONS_CODE", "LOCAL_AUTHORITY_DISTRICT_ONS",
    "REGION_ONS_CODE", "REGION_ONS", "BDUK_GIS", "BDUK_GIS_CONTRACT_SCOPE",
    "BDUK_GIS_FINAL_COVERAGE_DATE", "BDUK_GIS_CONTRACT_NAME", "BDUK_GIS_SUPPLIER",
    "BDUK_VOUCHERS", "BDUK_VOUCHERS_CONTRACT_NAME", "BDUK_VOUCHERS_SUPPLIER",
    "BDUK_SUPERFAST", "BDUK_SUPERFAST_CONTRACT_NAME", "BDUK_SUPERFAST_SUPPLIER",
    "BDUK_HUBS", "BDUK_HUBS_CONTRACT_NAME", "BDUK_HUBS_SUPPLIER",
)


def header_rows(path, required_names):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            raise ValueError("CSV has no header")
        names = [name.strip().upper() for name in reader.fieldnames]
        if len(set(names)) != len(names) or any(not name for name in names):
            raise ValueError("CSV has duplicate or empty column names")
        for name in required_names:
            if name not in names:
                raise ValueError(f"missing column {name}")
        reader.fieldnames = names
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"line {reader.line_num}: unexpected number of columns")
            yield {name: value.strip() for name, value in row.items()}


def raw_rows(path, columns):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        for row in reader:
            if len(row) != columns:
                raise ValueError(f"line {reader.line_num}: expected {columns} columns, got {len(row)}")
            yield [value.strip() for value in row]


def store_record(db, file_id, source, uprn, record_id, data):
    if not valid_uprn(uprn):
        raise ValueError(f"invalid UPRN: {uprn!r}")
    if not record_id:
        raise ValueError(f"missing record identifier for {source}")
    db.execute(
        "INSERT INTO records VALUES (?, ?, ?, ?, ?)",
        (uprn, file_id, source, record_id, json.dumps(data, ensure_ascii=False)),
    )


def ingest(db, file_id, source, path):
    count = skipped = 0
    linked = {
        "os_linked_usrn": "usrn",
        "os_linked_building_toid": "building_toid",
        "os_linked_road_toid": "road_toid",
    }
    if source in {"os_open_uprn", "ons_nsul", "epc", "bduk_omr"} | linked.keys():
        if source in linked:
            columns = ("IDENTIFIER_1", "IDENTIFIER_2")
        elif source == "os_open_uprn":
            columns = ("UPRN", "X_COORDINATE", "Y_COORDINATE", "LATITUDE", "LONGITUDE")
        elif source == "epc":
            columns = ("UPRN", "CERTIFICATE_NUMBER", "UPRN_SOURCE")
        elif source == "bduk_omr":
            columns = ("UPRN", "SUBSIDY_CONTROL_STATUS", "CURRENT_GIGABIT", "FUTURE_GIGABIT")
        else:
            columns = ("UPRN",)
        for row in header_rows(path, columns):
            if source in linked:
                uprn, record_id = row["IDENTIFIER_1"], row["IDENTIFIER_2"]
                data = {linked[source]: record_id, "confidence": row.get("CONFIDENCE")}
            else:
                uprn = row["UPRN"]
                if source == "epc" and not uprn:
                    skipped += 1
                    continue
                if source == "epc":
                    record_id = row["CERTIFICATE_NUMBER"]
                    fields = ("UPRN_SOURCE", "LODGEMENT_DATE", "INSPECTION_DATE",
                              "CURRENT_ENERGY_RATING", "POTENTIAL_ENERGY_RATING",
                              "ASSET_RATING_BAND", "REPORT_TYPE")
                    data = {field.lower(): row[field] for field in fields if field in row}
                elif source == "os_open_uprn":
                    record_id = uprn
                    data = {field.lower(): row[field] for field in
                            ("X_COORDINATE", "Y_COORDINATE", "LATITUDE", "LONGITUDE")}
                elif source == "bduk_omr":
                    record_id = uprn
                    data = {field.lower(): row[field] for field in BDUK_FIELDS if field in row}
                else:
                    record_id = uprn
                    data = {key.lower(): value for key, value in row.items()
                            if key != "UPRN" and "ADDRESS" not in key
                            and "POSTCODE" not in key and not key.startswith("PCD")}
            store_record(db, file_id, source, uprn, record_id, data)
            count += 1
    elif source in {"hmlr_uprn", "hmlr_inspire"}:
        for transaction_id, identifier in raw_rows(path, 2):
            if not transaction_id or not identifier:
                raise ValueError("empty transaction or linked identifier")
            if source == "hmlr_uprn":
                if not valid_uprn(identifier):
                    raise ValueError(f"invalid UPRN: {identifier!r}")
                db.execute("INSERT INTO transaction_uprns VALUES (?, ?, ?)",
                           (transaction_id, identifier, file_id))
            else:
                if not identifier.isascii() or not identifier.isdigit():
                    raise ValueError(f"invalid INSPIRE ID: {identifier!r}")
                db.execute("INSERT INTO transaction_inspire VALUES (?, ?, ?)",
                           (transaction_id, identifier, file_id))
            count += 1
    else:
        for row in raw_rows(path, 16):
            transaction_id = row[0]
            if not transaction_id or not row[1].isdigit():
                raise ValueError("invalid price paid transaction or price")
            if row[15] != "A":
                raise ValueError("price paid input must be a complete snapshot, not monthly changes")
            data = dict(zip(("price", "date", "property_type", "new_build", "tenure",
                             "ppd_category"), (row[1], row[2], row[4], row[5], row[6], row[14])))
            db.execute("INSERT INTO transactions VALUES (?, ?, ?)",
                       (transaction_id, file_id, json.dumps(data)))
            count += 1
    if count + skipped == 0:
        raise ValueError(f"source file has no records: {path}")
    return count, skipped
