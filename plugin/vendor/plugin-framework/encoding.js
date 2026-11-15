// Pure UTF-8 + base64 encoding for the plugin↔bridge wire format. Standard
// base64 (with +/ and =) is shell-safe when the payload is single-quoted, so no
// alphabet substitution happens here — the previous +/→%2B/_ escaping was not
// a reversible base64 variant and corrupted payloads (see the args-base64 wire
// test in tests/test_plugin_shim.mjs).
"use strict";

const B64_ALPHABET =
  "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/** Encode a JS string as UTF-8 bytes (array of numbers). */
function utf8Bytes(str) {
  const bytes = [];
  for (let i = 0; i < str.length; i++) {
    const code = str.codePointAt(i);
    if (code > 0xffff) i++; // consume the low surrogate of the pair
    if (code < 0x80) {
      bytes.push(code);
    } else if (code < 0x800) {
      bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
    } else if (code < 0x10000) {
      bytes.push(
        0xe0 | (code >> 12),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f)
      );
    } else {
      bytes.push(
        0xf0 | (code >> 18),
        0x80 | ((code >> 12) & 0x3f),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f)
      );
    }
  }
  return bytes;
}

/** Standard base64 of the UTF-8 encoding of `str`. */
function base64EncodeUtf8(str) {
  const bytes = utf8Bytes(String(str));
  let out = "";
  for (let i = 0; i < bytes.length; i += 3) {
    const b0 = bytes[i];
    const b1 = bytes[i + 1];
    const b2 = bytes[i + 2];
    out += B64_ALPHABET[b0 >> 2];
    out += B64_ALPHABET[((b0 & 3) << 4) | ((b1 === undefined ? 0 : b1) >> 4)];
    if (b1 === undefined) {
      out += "==";
      break;
    }
    out += B64_ALPHABET[((b1 & 15) << 2) | ((b2 === undefined ? 0 : b2) >> 6)];
    if (b2 === undefined) {
      out += "=";
      break;
    }
    out += B64_ALPHABET[b2 & 63];
  }
  return out;
}

module.exports = { utf8Bytes, base64EncodeUtf8 };
