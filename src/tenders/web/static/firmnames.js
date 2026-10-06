/* How a bidder's name is shown. Display only: links and filters use the raw
 * string. Same table and rules as src/tenders/firm_names.py (a test keeps
 * the ALIASES identical): see that file for why each entry exists. */
(function () {
  "use strict";
  var ALIASES = {
    "dnconstruction": "D N CONSTRUCTION",
    "sathiyaenterprises": "Sathiya Enterprises",
    "P.RADHA KRISHNAN(INDIVIDUAL)": "P. Radha Krishnan"
  };
  // Honorifics read as words, not initials: "SRI DURGA" is "Sri Durga".
  var HONORIFICS = { SRI: 1, SREE: 1, SHRI: 1, THIRU: 1 };
  function display(raw) {
    raw = String(raw || "").trim();
    if (Object.prototype.hasOwnProperty.call(ALIASES, raw)) return ALIASES[raw];
    var s = raw.replace(/\s*\((?:INDIVIDUAL|PROPRIETOR|PROPRIETORSHIP)\)\s*$/i, "")
      .replace(/^M\/S\.?\s*/i, "")
      .replace(/\b([A-Za-z])\.(?=[A-Za-z]{2,})/g, "$1. ")
      .replace(/\s+/g, " ").replace(/^[\s,.]+|[\s,.]+$/g, "");
    return s.split(" ").map(function (w) {
      var bare = w.replace(/[^A-Za-z]/g, "");
      return HONORIFICS[bare.toUpperCase()] || (bare && bare === bare.toUpperCase() && bare.length > 3)
        ? w.charAt(0) + w.slice(1).toLowerCase() : w;
    }).join(" ");
  }
  window.TNFirm = { display: display, aliases: ALIASES };
})();
