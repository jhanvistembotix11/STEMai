// Runs GenZie's own JavaScript (newrepo/GenZie/worker) on fixed inputs and saves what it gives into
// test_data/blocks_parity.json; test_blocks.py runs the Python port (app/blocks) on the same inputs
// and expects the same answers. Run it again after porting a GenZie change:
//   node blocks_parity.mjs [path/to/GenZie] [path/to/GenZie_Train_material/sb3]
// Both sides read STEMai's knowledge files and kits, so only the code is compared.

import { readFileSync, writeFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { inflateRawSync } from 'node:zlib';
import { pathToFileURL } from 'node:url';

var here = new URL('.', import.meta.url);
var G = process.argv[2] || new URL('../../GenZie/', here).pathname.replace(/^\/([A-Za-z]:)/, '$1');
var SB3 = process.argv[3] || join(G, '../../GenZie_Train_material/sb3/AI & Robotics');
async function gz(path) { return import(pathToFileURL(join(G, path)).href); }

var { parseKnowledge } = await gz('worker/knowledge.js');
var { liveCatalog } = await gz('worker/editor-data.js');
var { compileKnow, readLine } = await gz('worker/core/compiler.js');
var { toWords, variablesIn } = await gz('worker/core/blocktext.js');
var { canvasText } = await gz('worker/core/canvas.js');
var { mistakes } = await gz('worker/core/quality.js');
var { kitFor, withKit, pinNote, KIT_EXAMPLES } = await gz('worker/core/kits.js');
var { systemPrompt, catalogText, fixRequest } = await gz('worker/core/prompt.js');
var { readableStream } = await gz('worker/core/readable.js');
var { parseReply, extsUsed } = await gz('worker/core/reply.js');

function read(p) { return readFileSync(new URL(p, here), 'utf8'); }
var KN = 'app/blocks/knowledge/';
var K = parseKnowledge(read(KN + 'INSTRUCTIONS.md'), JSON.parse(read(KN + 'catalog.json')), read(KN + 'core-examples.jsonl'),
  JSON.parse(read(KN + 'extensions.json')), JSON.parse(read(KN + 'assets.json')), read(KN + 'BEHAVIOUR.md'), read(KN + 'PATTERNS.md'));
K.kits = JSON.parse(read(KN + 'kits.json'));
K.kitTests = JSON.parse(read(KN + 'kit-tests.json'));
var editor = { catalog: JSON.parse(read('test_data/editor_catalog.json')).catalog };
var core = liveCatalog(K.catalog, editor);
var catalogs = { core: core, iotAiKit: withKit(core, K.kits.iotAiKit, {}), intermediateKit: withKit(core, K.kits.intermediateKit, {}) };

// project.json out of an .sb3 (a zip), as GenZie's tools/sb3text.mjs reads it.
function projectJson(file) {
  var buf = readFileSync(file), eocd = buf.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  var n = buf.readUInt16LE(eocd + 10), p = buf.readUInt32LE(eocd + 16);
  for (var i = 0; i < n; i++) {
    var method = buf.readUInt16LE(p + 10), size = buf.readUInt32LE(p + 20), nameLen = buf.readUInt16LE(p + 28);
    var extra = buf.readUInt16LE(p + 30), comment = buf.readUInt16LE(p + 32), local = buf.readUInt32LE(p + 42);
    var name = buf.toString('utf8', p + 46, p + 46 + nameLen);
    if (name === 'project.json') {
      var start = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28), data = buf.subarray(start, start + size);
      return JSON.parse((method === 8 ? inflateRawSync(data) : data).toString('utf8'));
    }
    p += 46 + nameLen + extra + comment;
  }
  return null;
}

// Block ids and variable ids are random on each run: compare everything else.
function norm(r) {
  var xml = function (s) { return s.replace(/ id="[^"]*"/g, ''); };
  return { stacks: r.stacks.map(xml), skipped: r.skipped, count: r.count, headless: r.headless, orphans: r.orphans,
    rehomed: r.rehomed, adopted: r.adopted, missing: r.missing, calls: r.calls, exts: r.exts,
    vars: r.vars.map(function (v) { return v.name; }), casts: r.casts.map(function (v) { return v.name; }),
    lists: r.lists.map(function (v) { return v.name; }), sprites: r.sprites.map(function (s) { return s.name; }) };
}

// ── Inputs ──
var programs = [];
K.examples.forEach(function (e) {
  programs.push({ name: e.title, catalog: 'core', program: e.sprites.map(function (s) {
    return '### ' + s.name + '\n' + s.scripts.join('\n\n');
  }).join('\n\n') });
});
K.patterns.forEach(function (p) { programs.push({ name: 'pattern ' + p.name, catalog: 'core', program: '### Sprite1\n' + p.blocks }); });
Object.keys(K.kitTests).forEach(function (id) {
  K.kitTests[id].forEach(function (t) { programs.push({ name: 'kit test ' + t.title, catalog: id, program: '### Sprite1\n' + t.program }); });
});
Object.keys(KIT_EXAMPLES).forEach(function (id) {
  KIT_EXAMPLES[id].forEach(function (x) { programs.push({ name: id + ' ' + x[0], catalog: id, program: '### Sprite1\n' + x[1].join('\n') }); });
});
// Slips models make, and the edges of the reader.
[
  'when flag clicked\nforever\n  move (10) steps\n  if on edge, bounce\n  if <touching [edge v]?> then\n    turn right (15) degrees\n  else\n    say [Ouch!] for (2) seconds\n  end\nend\nsay [never]',
  'when green flag clicked\ngo to x:0 y:0\nset [score v] to (0)\nsay (score)\nsay (join [Score: ] (score))\nask [What is your name?] and wait\nsay [answer]\nsay (answer)\nstop [other scripts in sprite v]\nmove (5) steps',
  'when [space v] key pressed\nset [speed v] to (pick random (1) to (5))\nchange [speed v] by (floor (2.5))\nbroadcast [go v]\nwhen I receive [stop v]\nhide',
  'motion_movesteps STEPS=10\nwhen this sprite clicked\nhide\nset digital pin [13 v] out [high v]\nwait (1) seconds // a comment\n(x position)\nthis is not a block\nset [ v] effect to (50)',
  '### Stage\nwhen green flag clicked\nmove (10) steps\npen down\n### Cell (win check)\nwhen green flag clicked\nerase all\nset pen color to [#ff0000]\nset pen size to (3)\nchange pen (color v) by (10)\nMISSING a block that flies'
].forEach(function (p, i) { programs.push({ name: 'edge ' + i, catalog: 'core', program: p }); });
[
  'when green flag clicked\nset pin [IO2 v] mode [output v]\nforever\n  set digital pin [IO2 v] out [high v]\n  wait (0.5) seconds\n  set digital pin [IO2 v] out [low v]\n  wait (0.5) seconds\nend',
  'when green flag clicked\nserial [0 v] begin baudrate [9600 v]\nforever\n  serial [0 v] print (read analog pin [IO34 v]) [warp v]\n  say (DHT [1 v] read temperature [°C v])\nend',
  'when Arduino begin\ninit DHT sensor [1 v] pin [IO4 v] model [DHT11 v]\nforever\n  if <(ultrasonic sensor pin TRIG [IO17 v] ECHO [IO16 v] read distance [cm v]) < (20)> then\n    dcmotor [M1 v] direction [stop v] motor [M2 v] direction [stop v]\n  end\nend',
  'when green flag clicked\nset digital pin 10 out low\nset pin [IO99 v] mode [output v]\nserial [0 v] print [] [v]'
].forEach(function (p, i) { programs.push({ name: 'robotics ' + i, catalog: 'intermediateKit', program: p }); });

// Real AI and Robotics kit projects: their scripts in Scratch's words, then compiled back.
var canvases = [];
try {
  readdirSync(SB3).filter(function (f) { return /\.sb3$/i.test(f); }).sort().forEach(function (f) {
    var pj = projectJson(join(SB3, f));
    if (!pj) return;
    var targets = pj.targets.map(function (t) { return { name: t.isStage ? 'Stage' : t.name, isStage: !!t.isStage, blocks: t.blocks || {} }; })
      .filter(function (t) { return Object.keys(t.blocks).length; });
    var text = canvasText(targets, catalogs.intermediateKit);
    if (!text || /\/\/ (videoSensing|faceDetection|handDetection|ml|poseDetection|teachable)/i.test(text)) return;   // camera AI: out of scope
    if (JSON.stringify(targets).length > 60000) return;
    canvases.push({ name: f, catalog: 'intermediateKit', targets: targets, text: text });
    programs.push({ name: 'sb3 ' + f, catalog: 'intermediateKit', program: text });
  });
} catch (e) { console.warn('No AI and Robotics projects read from ' + SB3 + ': ' + e.message); }

// ── Outputs ──
var lines = [], seen = {};
programs.forEach(function (p) {
  var vars = variablesIn(p.program);
  p.program.split('\n').forEach(function (l) {
    var t = l.trim();
    if (!t || /^#|^(else|end)$/.test(t) || seen[p.catalog + t]) return;
    seen[p.catalog + t] = 1;
    lines.push({ catalog: p.catalog, line: t, vars: vars, out: readLine(t, catalogs[p.catalog], vars) });
  });
  var r = compileKnow(p.program, catalogs[p.catalog], null);
  p.result = norm(r);
  p.mistakes = mistakes(r);
  var shown = '';
  readableStream(catalogs[p.catalog], function (t) { shown += t; })('PROGRAM\n' + p.program + '\n');
  p.readable = shown;
});
var words = {};
Object.keys(catalogs).forEach(function (c) {
  words[c] = Object.keys(catalogs[c]).map(function (op) { return [op, toWords({ op: op, args: {} }, catalogs[c], true)]; });
});
var also = { event_whenarduinobegin: null };
Object.keys(K.kits.intermediateKit.blocks).forEach(function (op) { also[op] = 'AI and Robotics kit: ' + op.split('_')[1]; });

var st = { realtime: true, board: null, exts: [], deviceExts: [], sprites: ['Sprite1'], editing: 'Sprite1', vars: ['score'],
  costumes: { Stage: ['backdrop1'], Sprite1: ['costume1', 'costume2'] },
  boards: [{ deviceId: 'intermediateKit', name: 'AI & Robotics', programMode: ['realtime', 'upload'] }, { deviceId: 'arduinoUno', name: 'Arduino Uno', programMode: ['realtime', 'upload'] }] };
var prompts = [
  { name: 'core', prompt: 'Make a cat that chases the mouse and says meow when it catches it', state: st, canvas: '' },
  { name: 'kit', prompt: 'Drive the robot forward and stop when the ultrasonic sensor sees something close', state: st, canvas: '' },
  { name: 'kit test', prompt: 'Turn on the LED when the potentiometer on the robotics kit is turned past half way', state: st, canvas: '' },
  { name: 'canvas', prompt: 'make it faster', state: Object.assign({}, st, { board: 'intermediateKit' }), canvas: canvases.length ? canvases[0].text : '' }
].map(function (x) {
  var kit = kitFor(x.prompt, x.state, K.kits);
  var cat = withKit(core, kit, x.state);
  return Object.assign(x, { kit: kit ? kit.id : null, system: systemPrompt(K, x.state, cat, x.prompt, [], x.canvas, kit).system });
});
var kitCases = ['Blink an LED on pin 13 every second', 'Drive forward with the AI and Robotics kit', 'Show the temperature on the AI and IoT kit',
  'Make it faster', 'A pong game on a board of bricks', 'Make a robot sprite dance', 'turn the servo to 90 degrees', 'read the IoT humidity sensor',
  'internet of things weather station', 'robotics car that avoids walls'].map(function (q, i) {
  var s = i === 3 || i === 2 ? { board: 'intermediateKit' } : {};
  var k = kitFor(q, s, K.kits);
  return { prompt: q, state: s, kit: k ? k.id : null };
});
var replies = ['MESSAGE\nHi there\nPLAN\n- one\n- two\nSETUP\nmode: realtime\nboard: intermediateKit\nextensions: pen, motion\nbackdrops: Beach Malibu, Nowhere\nsprites: Button2 as Yes\nPROGRAM\n### Sprite1\nwhen flag clicked\npen down',
  '## MESSAGE\nJust an answer.', '**PLAN:**\n1. do it\nmotion_movesteps STEPS=10\nmove (10) steps'].map(function (t) {
  var p = parseReply(t);
  return { text: t, parsed: p, exts: extsUsed(p.program, [], core) };
});
var pinCases = [['use pin87 for led on off', ['Plug the LED into pin 13.']], ['use pin 87 for the LED', ['There is no pin 87 on the kit, so I used pin 13.']],
  ['blink the LED on pin 13', ['Plug the LED into pin 13.']], ['read GPIO 40 and IO 2', []], ['light on pin a3', []]].map(function (x) {
  var program = 'when green flag clicked\nset pin [13 v] mode [output v]';
  return { kit: 'intermediateKit', prompt: x[0], program: program, message: x[1], out: pinNote(K.kits.intermediateKit, x[0], program, x[1]) };
});
var fix = fixRequest(['line one — not a block in this editor'], ['arduino_pin_setPinMode'], catalogs.intermediateKit, st, []);

writeFileSync(new URL('test_data/blocks_parity.json', here), JSON.stringify({
  note: 'Written by blocks_parity.mjs from GenZie\'s JavaScript; do not edit by hand.',
  lines: lines, programs: programs, canvases: canvases, words: words,
  catalogText: { core: catalogText(core), kit: catalogText(catalogs.intermediateKit, null, also) },
  prompts: prompts, kitCases: kitCases, pinCases: pinCases, replies: replies, fix: fix
}));
var ok = programs.filter(function (p) { return p.name.indexOf('sb3 ') === 0 && !p.result.skipped.length; }).length;
console.log(lines.length + ' lines, ' + programs.length + ' programs, ' + canvases.length + ' AI and Robotics projects (' + ok +
  ' compile back with no line left out), ' + prompts.length + ' prompts');
