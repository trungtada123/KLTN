# Astro Fi identity v1

The identity combines a four-point navigation star, one orbital ring and a gold satellite point. The avatar uses dimensional teal facets; small icons use the same silhouette with flat mint/teal fills on midnight navy for legibility.

## Deliverables

- `frontend/public/brand/astro-fi-avatar-v1.png`: original generated transparent avatar, 1254 × 1254, preserved without image edits.
- `frontend/public/brand/astro-fi-favicon-v1.svg`: native vector favicon.
- `frontend/public/brand/astro-fi-favicon-v1.ico`: 16/32/48 pixel favicon container.
- `frontend/public/brand/astro-fi-icon-{16,32,48,180,512}-v1.png`: browser-rendered exports of the native vector, including the 180 pixel Apple touch icon.
- `frontend/public/favicon.ico`: browser default favicon route.

The avatar is shown on the chat welcome screen and assistant turns. The compact vector is shared by the app navigation and progress header. Transparent padding is preserved; avoid cropping the star tips or orbital ring.

## Production method and final avatar prompt

Avatar generated with the built-in imagegen tool using the imagegen skill. Favicon drawn as a native SVG and rendered at its intended sizes in the browser; it is a compact interpretation of the avatar rather than a separate generated image.

```text
Use case: logo-brand. Asset type: polished square application avatar for Astro Fi, a Vietnamese evidence-based financial multi-agent research assistant. Primary request: create a beautiful distinctive premium app identity, one centered icon only. Subject: an abstract luminous four-point navigation star formed by sculptural interlocking teal facets, swept by one fine elliptical orbital arc, with a single small warm gold satellite point. The star subtly suggests an ascending A without literal text. Style: elegant minimal dimensional brand symbol, crisp geometry, very restrained satin-glass and metallic surface accents, purposeful professional financial technology identity, not a cartoon. Composition: square, centered, fills about 75% of image; strong readable silhouette; safe padding for circular avatar crop; isolated on genuinely transparent background. Palette: deep midnight navy #102B35, jade teal #0C837B, pale mint #CBEEE7, tiny brushed gold #C98A1F accent. Lighting: softly luminous polished edges with subtle depth, no huge cast shadow or outer glow. Constraints: ONLY one icon; no wordmark, no text, no letters, no mockup, no scene, no border, no charts or dollar signs, no tiny decorative starfield. Beautiful at 48px and convincing at full resolution.
```
