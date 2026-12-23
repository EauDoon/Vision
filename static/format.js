"use strict";
// Exact display helpers shared by the explorer and watch pages. Amounts stay
// strings throughout: a JavaScript number would round large raw values.
const VisionFormat = (() => {
  let directory = [];
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function scale(raw, decimals) {
    const digits = String(raw).padStart(decimals + 1, "0");
    const whole = decimals ? digits.slice(0, -decimals) : digits;
    const fraction = decimals ? digits.slice(-decimals).replace(/0+$/, "") : "";
    return whole.replace(/\B(?=(\d{3})+$)/g, ",") + (fraction ? "." + fraction : "");
  }

  // A label only describes an address inside its own evidence set.
  function label(address, live) {
    return directory.find(row => row.address === address && (row.dataset === "synthetic") === !live);
  }

  // `note` is set when the unit comes from a reference and not from the event.
  function amount(raw, {asset, contract, decimals, live}) {
    if (!/^\d+$/.test(String(raw))) return {text: "Invalid amount", note: "The saved amount is not a whole number."};
    if (!contract) return {text: scale(raw, 18) + " ETH", note: ""};
    const known = label(contract, live);
    if (Number.isInteger(decimals) && decimals >= 0 && decimals <= 36) {
      return {text: scale(raw, decimals) + " " + (known?.symbol || asset), note: ""};
    }
    if (known && Number.isInteger(known.decimals)) {
      return {text: scale(raw, known.decimals) + " " + known.symbol,
        note: raw + " raw. Decimals from the label directory."};
    }
    return {text: scale(raw, 0) + " raw units",
      note: "Decimals unverified for " + contract.slice(0, 8) + "…" + contract.slice(-6)};
  }

  function time(stamp) {
    const parts = /^(\d{4})-(\d\d)-(\d\d)T(\d\d:\d\d:\d\d)/.exec(stamp || "");
    return parts ? parts[3] + " " + months[Number(parts[2]) - 1] + " " + parts[1] + ", " + parts[4] + " UTC"
      : stamp || "Time unavailable";
  }

  function date(day) {
    const parts = /^(\d{4})-(\d\d)-(\d\d)$/.exec(day || "");
    return parts ? parts[3] + " " + months[Number(parts[2]) - 1] + " " + parts[1] : day || "Date unavailable";
  }

  return {date, scale, label, amount, time, setDirectory(rows) { directory = rows; }};
})();
