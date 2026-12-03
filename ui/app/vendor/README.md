# Vendored browser libraries

## livekit-client 2.26.2

- File: `livekit-client-2.26.2.umd.js`, byte-identical to `dist/livekit-client.umd.js`
  in the npm package `livekit-client@2.26.2`.
- npm integrity of the package tarball:
  `sha512-SfY8Z/chzonpng1fyRxrzBOwJXeOMf2eDdlaTvKa8Bm8E35c8hPEzDCRT2YiUqQr1lWXPFiW3nWTlhrWWB2TjQ==`
- sha256 of the file: `98f28b9999472f45fb933b1ee566fefb6abed399f8154345642fce8de4aa2494`
- Subresource Integrity used by the app:
  `sha384-A7RBesqWh17m7RRhJpsh7+TrfSj2rRr9ebDo8KtEKDE+aDZJ/ucv1zOUe8kGmXZB`
- License: Apache-2.0 (`LICENSE-livekit-client`).
- Used by: the app's live call (WP61), loaded only when a signed-in owner
  taps to talk. `tests/test_app_voice_wp61.py` checks the hashes.

To upgrade: download the new tarball with `npm pack livekit-client@<version>`, check its
integrity against `npm view livekit-client@<version> dist.integrity`, copy
`dist/livekit-client.umd.js` here under the new version's name, and update the
file name and SRI in `ui/app/index.html`, this note, and the test.
