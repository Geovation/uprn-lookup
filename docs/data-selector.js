"use strict";

const sources = [
  ["os_open_uprn", "OS Open UPRN", "Great Britain; UPRNs and coordinates."],
  ["ons_nsul", "ONS National Statistics UPRN Lookup", "Great Britain; geography codes, excluding postcodes."],
  ["epc", "Energy performance certificates", "England and Wales; domestic and non-domestic certificates."],
  ["bduk_omr", "BDUK open market review and plans", "England and Wales; connectivity and plans, excluding postcodes."],
  ["os_linked_usrn", "OS linked street identifiers", "Great Britain; UPRN to USRN."],
  ["os_linked_building_toid", "OS linked building identifiers", "Great Britain; UPRN to building TOID."],
  ["os_linked_road_toid", "OS linked road identifiers", "Great Britain; UPRN to road-link TOID."],
  ["hmlr_uprn", "HMLR transaction-to-UPRN", "England and Wales; collected monthly releases."],
  ["hmlr_inspire", "HMLR transaction-to-INSPIRE", "England and Wales; collected monthly releases."],
  ["hmlr_price_paid", "HMLR Price Paid", "England and Wales; complete snapshot."]
];

const container = document.getElementById("sources");
for (const [id, title, description] of sources) {
  const fieldset = document.createElement("fieldset");
  fieldset.innerHTML = `
    <legend><label><input type="checkbox" name="${id}"> ${title}</label></legend>
    <p>${description}</p>`;
  container.append(fieldset);
}

function updateCommands() {
  const chosen = sources.map(([id]) => id)
    .filter(id => document.querySelector(`input[name="${id}"]`).checked);
  const format = document.getElementById("format").value;
  const terms = document.getElementById("accept-price-terms");
  document.getElementById("epc-note").hidden = !chosen.includes("epc");
  document.getElementById("price-terms").hidden = !chosen.includes("hmlr_price_paid");
  if (!chosen.includes("hmlr_price_paid")) terms.checked = false;
  if (!chosen.length) {
    document.getElementById("commands").textContent = "Select at least one dataset.";
    return;
  }
  const names = chosen.join(" ");
  const install = format === "duckdb" ? "python3 -m pip install -r requirements-duckdb.txt &&\n" : "";
  const acceptance = chosen.includes("hmlr_price_paid") && terms.checked ? " --accept-price-paid-terms" : "";
  document.getElementById("commands").textContent = install +
    `python3 uprn_lookup.py fetch --sources ${names}${acceptance} &&\n` +
    `python3 uprn_lookup.py build-selected --sources ${names} --format ${format} &&\n` +
    `python3 uprn_lookup.py lookup lookup.${format} 100023336956`;
}

document.getElementById("selector").addEventListener("change", updateCommands);
document.getElementById("selector").addEventListener("submit", event => event.preventDefault());
updateCommands();
