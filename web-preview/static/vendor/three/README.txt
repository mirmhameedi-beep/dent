three@0.170.0 (MIT, see LICENSE), vendored so the page does not execute third-party CDN code.
Files are byte-for-byte from unpkg: build/three.module.min.js (minified: 675 KB, about 170 KB gzipped)
and examples/jsm/controls/OrbitControls.js.
three.module.min.js is requested with ?v=0.170.0 so it can be cached as immutable; bump the query
together with the files when upgrading, and re-check the import map in index.html.
