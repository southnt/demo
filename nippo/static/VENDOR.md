# Vendored files

`mermaid.min.js`: mermaid 12.4.1 (MIT, see `mermaid.LICENSE`), the `dist/mermaid.min.js` of the npm package.
Kept here so `nippo web` loads nothing from the Internet.

    npm pack mermaid@12.4.1   # npm checks the registry integrity hash
    tar -xzf mermaid-12.4.1.tgz package/dist/mermaid.min.js package/LICENSE

sha256 of mermaid.min.js: 9b5293fd4b93ee841010d1089147c585d2a29a7f9605070d2a0d8d3c32f90820

`jbmono-{latin,latin-ext,vi}.woff2`: JetBrains Mono (variable weight, OFL-1.1, see `jbmono.LICENSE`), the
`latin`, `latin-ext` and `vietnamese` normal subsets of `@fontsource-variable/jetbrains-mono@5.3.1`. Used by `review.css`.

    npm pack @fontsource-variable/jetbrains-mono@5.3.1
    tar -xzf fontsource-variable-jetbrains-mono-5.3.1.tgz   # package/files/jetbrains-mono-*-wght-normal.woff2

sha256: latin 18be452724bfdc236c074ca94a249a7f41a86752c7d04ab258ce9ed5651f6a7e,
latin-ext 79bfdab9ba467e26eea4122e6f2567e188dd8a09a8c730d501fc487c4ab99c6e,
vi 2288795da89dd97e648954b96e22b4501bd85dfc453264460b252f888b582ca2

## Be Vietnam Pro (review.css, ResearchRadar-style theme)

Source: npm `@fontsource/be-vietnam-pro@5.3.1` (`npm pack`), files/be-vietnam-pro-<subset>-<weight>-normal.woff2 renamed bvp-<latin|latin-ext|vi>-<weight>.woff2.
Weights 400/500/600/700, subsets latin, latin-ext, vietnamese. License: SIL OFL 1.1 (bvp.LICENSE). Chosen over DM Sans, which has no Vietnamese subset.

```
03d1b589cff172e1a670b3573e731d3380bc326f80cf83b0d3504e3188e2e074  bvp-latin-400.woff2
b621f77d35f777023aa11ca524462d511b4b28a813adbc0e9d15a10fc61dfe4e  bvp-latin-500.woff2
9503dec2a7c532c8331e9600bcafea287a4fd208573b8668d85ab8d8de1863c7  bvp-latin-600.woff2
a193dd87699bd2e18ddf72dc271493ea82a23dad9f5c334d9f2a257b1e05fc30  bvp-latin-700.woff2
f7a2811e471c2973a1179ce39da3ad6bb8082381aa8d1535ccfcbc3d6d78a052  bvp-latin-ext-400.woff2
947d592eb7676914507ff68fc11fcf2cfdecd6ebaf0fa2af6047f66a63ea7d0f  bvp-latin-ext-500.woff2
20cc75daeaaaa0fa8af2b616b2de2b2900f0ce14ae8e9faa47d272cedd93827f  bvp-latin-ext-600.woff2
33d57e5bd840b03921568e08d2be1082d453e55f1ba55f421e41a1aa54e12601  bvp-latin-ext-700.woff2
dc085e2fba3414e5c5bf1e6172f921a9f81c5859946a4ed3d63c1e470d96a9e2  bvp-vi-400.woff2
86341610cbe907eecf461c9159c168d5efb52bb1a33963813a08f520555d8e66  bvp-vi-500.woff2
97658c6f9a384f29a3005c3d96e2a0d1c810192cf68979071c290f5a377a9f99  bvp-vi-600.woff2
4f58af2d1c3e28a9ba14c51c82db2751d78344b75bdcb34de24a1031ebe59da6  bvp-vi-700.woff2
```
