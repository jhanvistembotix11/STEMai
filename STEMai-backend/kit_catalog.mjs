// The STEMbotix kits' blocks and pins, read from STEMai's own Blockzie build into
// app/blocks/knowledge/kits.json, so the model only writes kit blocks this editor really has.
//   node kit_catalog.mjs [../STEMai-frontend/static/blockzie/lib.min.js]
// Run it again whenever static/blockzie is replaced with a newer Blockzie build.
//
// From GenZie's tools/kit-catalog.mjs (which reads the device files one by one); here the two device
// modules are cut out of the webpack bundle. Each is a Blockzie device extension: it is run with
// stand-ins for the editor's modules, and its getInfo() gives every block, with its words, slots and
// dropdown choices, in the catalog shape app/blocks reads. Blocks are registered as
// arduino_<category>_<opcode>, as Blockzie does for every Arduino-type device.

import { readFileSync, writeFileSync } from 'node:fs';

var KITS = [
  { dir: 'iotAiKit', name: 'AI and IoT kit', chip: 'Arduino Uno' },
  { dir: 'intermediateKit', name: 'AI and Robotics kit', chip: 'ESP32' }
];

var bundle = readFileSync(process.argv[2] || new URL('../STEMai-frontend/static/blockzie/lib.min.js', import.meta.url), 'utf8');

// The body of one webpack module: from its function header to the `/***/ })` that closes it.
function moduleSource(dir) {
  var start = bundle.indexOf('/***/ "./node_modules/blockzie-vm/src/devices/' + dir + '/index.js":');
  if (start < 0) throw new Error('No ' + dir + ' device in the bundle.');
  var head = '/***/ (function(module, exports, __webpack_require__) {';
  var from = bundle.indexOf(head, start) + head.length;
  var to = bundle.indexOf('\n/***/ })', from);
  return bundle.slice(from, to);
}

// The editor's modules, as far as getInfo() and the constructor use them.
var named = new Proxy({}, { get: function (o, k) { return typeof k === 'string' ? k.toLowerCase() : undefined; } });
function formatMessage(m) { return typeof m === 'string' ? m : m.default; }
formatMessage.setup = function () {};
class Peripheral { constructor() {} }
// The constructors also draw a board picker on the page; a stand-in that accepts anything is enough.
var anything = new Proxy(function () {}, {
  get: function (o, k) { return k === Symbol.toPrimitive ? function () { return ''; } : anything; },
  apply: function () { return anything; }, construct: function () { return anything; }, set: function () { return true; }
});
function load(src) {
  var mod = { exports: {} };
  function require(name) {
    if (/format-message/.test(name)) return formatMessage;
    if (/argument-type|block-type|program-mode-type/.test(name)) return named;
    return Peripheral;
  }
  var page = ['document', 'window', 'localStorage', 'MutationObserver', 'alert', 'prompt'];
  new Function(['__webpack_require__', 'module', 'exports'].concat(page).join(','), src)
    .apply(null, [require, mod, mod.exports].concat(page.map(function () { return anything; })));
  return mod.exports.default || mod.exports;
}

var PRIM = { number: 4, angle: 4, uint8_number: 4, string: 10 };

function items(menu) {
  var list = Array.isArray(menu) ? menu : menu && menu.items;
  if (!Array.isArray(list)) return null;   // a menu built while the editor runs
  return list.map(function (x) { return typeof x === 'object' ? { text: String(x.text), value: String(x.value) } : { text: String(x), value: String(x) }; });
}

function read(kit) {
  var Device = load(moduleSource(kit.dir)), runtime = new Proxy({}, { get: function () { return function () {}; } });
  var dev = new Device(runtime, Device.DEVICE_ID);
  var out = { id: Device.DEVICE_ID, name: kit.name, chip: kit.chip, categories: [], blocks: {}, menus: {} };
  dev.getInfo().forEach(function (cat) {
    var menus = cat.menus || {};
    out.categories.push({ id: cat.id, name: cat.name, blocks: 0 });
    (cat.blocks || []).forEach(function (b) {
      if (!b || typeof b !== 'object' || !b.opcode || b.hideFromPalette) return;
      // `map [DATA] from ([ARG0], [ARG1])`: slots inside brackets and commas cannot be read as slots, so
      // the label becomes `map [DATA] from [ARG0] [ARG1]` (written `map (x) from (0) (4095)`).
      var label = String(b.text).replace(/\(\s*(\[[A-Za-z0-9_]+\])\s*,\s*(\[[A-Za-z0-9_]+\])\s*\)/g, '$1 $2');
      var op = 'arduino_' + cat.id + '_' + b.opcode, entry = { label: label, type: b.blockType, inputs: {}, fields: [], choices: {}, source: 'kit' };
      Object.keys(b.arguments || {}).forEach(function (name) {
        var a = b.arguments[name], m = a.menu && menus[a.menu], list = m && items(m);
        if (list) {
          // The values a block stores ("13", not the menu's "IO13"), as the open editor reports them
          // and as the kit's own projects are saved.
          entry.choices[name] = list.map(function (x) { return x.value; });
          out.menus[a.menu] = list;
          if (m.acceptReporters) entry.inputs[name] = { menu: 'arduino_' + cat.id + '_menu_' + a.menu, field: a.menu };
          else entry.fields.push(name);
        } else {
          entry.inputs[name] = { prim: PRIM[a.type] || 10 };
        }
      });
      if (!Object.keys(entry.choices).length) delete entry.choices;
      out.blocks[op] = entry;
      out.categories[out.categories.length - 1].blocks++;
    });
  });
  return out;
}

var kits = {};
KITS.forEach(function (kit) {
  var k = read(kit);
  kits[k.id] = k;
  console.log(k.id + ' (' + k.name + ', ' + k.chip + '): ' + Object.keys(k.blocks).length + ' blocks in ' +
    k.categories.map(function (c) { return c.id + ' ' + c.blocks; }).join(', '));
});
writeFileSync(new URL('./app/blocks/knowledge/kits.json', import.meta.url), JSON.stringify(kits, null, 1) + '\n');
