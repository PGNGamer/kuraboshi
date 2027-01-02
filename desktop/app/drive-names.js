// The same on Linux and Mac: what goes wrong with a drive, and what its folder is called.
'use strict';
class DriveTrouble extends Error { constructor(text, code) { super(text); this.code = code; } }

// A folder name for each drive. Two with the same name get their key behind it.
function names(all) {
  const out = {}, used = new Set();
  for (const d of all) {
    let n = d.name.replace(/[/\0]/g, '-').replace(/^\.+/, '').trim().slice(0, 100) || d.key;
    if (used.has(n.toLowerCase())) n += ' (' + d.key + ')';
    used.add(n.toLowerCase());
    out[d.key] = n;
  }
  return out;
}
module.exports = { DriveTrouble, names };
