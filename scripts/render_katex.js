#!/usr/bin/env node
/*
 * Batch-render TeX formulas with the bundled KaTeX build.
 *
 * Usage:
 *   node render_katex.js [path/to/katex.min.js] < input.json
 *
 * stdin JSON:  { "macros": { "\\R": "\\mathbb{R}" },
 *                "formulas": [ { "tex": "x^2", "display": false } ] }
 * stdout JSON: { "version": "0.16.11", "results": [ { "index": 0, "ok": true,
 *                "html": "..." }, { "index": 1, "ok": false, "error": "..." } ] }
 *
 * A parse error in one formula never aborts the batch: it is returned as a
 * result with ok=false. Invalid input or a broken KaTeX install exits non-zero.
 */
'use strict';

const fs = require('fs');
const path = require('path');

function fail(message, code) {
  process.stderr.write('render_katex: ' + message + '\n');
  process.exit(code || 2);
}

function readStdin() {
  return new Promise((resolve, reject) => {
    const chunks = [];
    process.stdin.on('data', (chunk) => chunks.push(chunk));
    process.stdin.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    process.stdin.on('error', reject);
  });
}

function main() {
  const katexPath = process.argv[2]
    ? path.resolve(process.argv[2])
    : path.join(__dirname, '..', 'assets', 'katex', 'katex.min.js');

  if (!fs.existsSync(katexPath)) {
    fail('KaTeX build not found: ' + katexPath);
  }

  let katex;
  try {
    katex = require(katexPath);
  } catch (err) {
    fail('could not load KaTeX from ' + katexPath + ': ' + (err && err.message));
  }
  if (!katex || typeof katex.renderToString !== 'function') {
    fail('KaTeX loaded but renderToString is unavailable');
  }

  readStdin().then((raw) => {
    let input;
    try {
      input = JSON.parse(raw);
    } catch (err) {
      fail('stdin is not valid JSON: ' + (err && err.message));
    }
    if (!input || !Array.isArray(input.formulas)) {
      fail('stdin JSON must contain a "formulas" array');
    }
    const macros = input.macros === undefined || input.macros === null ? {} : input.macros;
    if (typeof macros !== 'object' || Array.isArray(macros)) {
      fail('"macros" must be an object mapping command names to TeX');
    }
    for (const key of Object.keys(macros)) {
      if (typeof key !== 'string' || typeof macros[key] !== 'string') {
        fail('every macro must map a command name to a TeX string');
      }
    }

    const results = [];
    for (let i = 0; i < input.formulas.length; i += 1) {
      const formula = input.formulas[i] || {};
      const tex = formula.tex;
      const display = formula.display === true;
      if (typeof tex !== 'string') {
        results.push({ index: i, ok: false, error: 'formula "tex" must be a string' });
        continue;
      }
      try {
        const html = katex.renderToString(tex, {
          displayMode: display,
          throwOnError: true,
          strict: 'ignore',
          macros: macros,
          trust: false
        });
        results.push({ index: i, ok: true, html: html });
      } catch (err) {
        results.push({
          index: i,
          ok: false,
          error: err && err.message ? String(err.message) : String(err)
        });
      }
    }

    process.stdout.write(JSON.stringify({ version: katex.version || null, results: results }));
  }).catch((err) => {
    fail('read error: ' + (err && err.message));
  });
}

main();
