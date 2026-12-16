"""Publisher endpoints and pinned releases used by the download workflow."""

OS_API = "https://api.os.uk/downloads/v1/products"
NSUL_URL = "https://www.arcgis.com/sharing/rest/content/items/03c840334eb3496a97574abe1f86af10/data"
NSUL_RELEASE = "2026-09-epoch-128"
BDUK_PUBLICATION = "https://www.gov.uk/api/content/government/publications/may-2026-omr-and-premises-in-bduk-plans-england-and-wales"
BDUK_RELEASE = "2026-05"
EPC_API = "https://api.get-energy-performance-data.communities.gov.uk/api/files"
HMLR_API = "https://www.gov.uk/api/content/government/statistical-data-sets/"
PRICE_PAID_TERMS = "https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads#using-or-publishing-our-price-paid-data"

OS_PRODUCTS = {
    "os_open_uprn": ("OpenUPRN", None, r"osopenuprn_.*\.csv"),
    "os_linked_usrn": ("LIDS", "BLPU-UPRN-Street-USRN-11", r"BLPU_UPRN_Street_USRN_11\.csv"),
    "os_linked_building_toid": ("LIDS", "BLPU-UPRN-TopographicArea-TOID-5", r"BLPU_UPRN_TopographicArea_TOID_5\.csv"),
    "os_linked_road_toid": ("LIDS", "BLPU-UPRN-RoadLink-TOID-9", r"BLPU_UPRN_RoadLink_TOID_9\.csv"),
}
HMLR_LOOKUPS = {
    "hmlr_uprn": ("transaction-unique-identifier-and-uprn-look-up-table-dataset", "pp-uprn-lookup"),
    "hmlr_inspire": ("transaction-unique-identifier-and-inspire-id-look-up-table-dataset", "pp-inspire-id-lookup"),
}
