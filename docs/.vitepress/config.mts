import { defineConfig } from "vitepress";
import { withMermaid } from "vitepress-plugin-mermaid";

// Developer documentation: locally with `just docs` (or `npm run dev` in docs/),
// and published to GitHub Pages by .github/workflows/docs.yml, which sets
// DOCS_BASE to the Pages path (/<repo>/). See build/docs-site.md.
const repo = "https://github.com/YCGS-lab/multi-resolution-new-haven";

export default withMermaid(
  defineConfig({
    base: process.env.DOCS_BASE || "/",
    title: "Bowerbird (New Haven at many resolutions)",
    description: "How the data pipeline and the map viewer work",
    lang: "en-US",
    cleanUrls: true,
    lastUpdated: false,
    // Pages outside the documentation proper.
    srcExclude: ["README.md", "node_modules/**"],
    // The update procedure in deck-gl-raster.md mentions local servers.
    ignoreDeadLinks: "localhostLinks",
    markdown: {
      // Off: snippets are regions of files, so numbers starting at 1 would mislead.
      lineNumbers: false,
    },
    themeConfig: {
      outline: { level: [2, 3] },
      search: { provider: "local" },
      socialLinks: [{ icon: "github", link: repo }],
      editLink: { pattern: `${repo}/edit/main/docs/:path`, text: "Edit this page on GitHub" },
      nav: [
        { text: "Overview", link: "/" },
        { text: "Data pipeline", link: "/pipeline/" },
        { text: "Map viewer", link: "/website/" },
        { text: "Tiler", link: "/tiler/" },
        { text: "Build & deploy", link: "/build/" },
        { text: "Old vs new", link: "/comparison/" },
        { text: "Issues", link: "/issues" },
      ],
      sidebar: [
        {
          text: "Start here",
          items: [
            { text: "Overview", link: "/" },
            { text: "How to read these docs", link: "/guide/reading" },
            { text: "Glossary", link: "/guide/glossary" },
            { text: "Issues and improvements", link: "/issues" },
          ],
        },
        {
          text: "Data pipeline (Python)",
          items: [
            { text: "Overview", link: "/pipeline/" },
            { text: "Views and grids", link: "/pipeline/views-and-grids" },
            { text: "Figures", link: "/pipeline/figures" },
            { text: "Remote services", link: "/pipeline/remote" },
            { text: "Website data and the catalog", link: "/pipeline/website-data" },
            {
              text: "Datasets",
              link: "/pipeline/datasets/",
              collapsed: false,
              items: [
                { text: "Optical imagery", link: "/pipeline/datasets/optical" },
                { text: "Temperature", link: "/pipeline/datasets/temperature" },
                { text: "Water and night lights", link: "/pipeline/datasets/water-and-lights" },
                { text: "Elevation", link: "/pipeline/datasets/elevation" },
                { text: "Vegetation and land cover", link: "/pipeline/datasets/vegetation-and-land-cover" },
                { text: "Radar (NISAR)", link: "/pipeline/datasets/radar" },
                { text: "Street maps and landmarks", link: "/pipeline/datasets/maps-and-landmarks" },
              ],
            },
          ],
        },
        {
          text: "Map viewer (JavaScript)",
          items: [
            { text: "Overview", link: "/website/" },
            { text: "Catalog and coordinates", link: "/website/catalog" },
            { text: "Map views", link: "/website/map-views" },
            { text: "Tile layers (one API)", link: "/website/tiles" },
            { text: "One tile API: before and after", link: "/website/single-api" },
            { text: "Viewer, compare and grid", link: "/website/viewer-and-grid" },
            { text: "Time, credentials, animation", link: "/website/time" },
            { text: "Page, picker and URL state", link: "/website/page" },
            { text: "Place search", link: "/website/search" },
            { text: "Accessibility: audit and plan", link: "/website/accessibility" },
          ],
        },
        {
          text: "Tiler (titiler on AWS)",
          items: [
            { text: "Overview", link: "/tiler/" },
            { text: "One API for every map", link: "/tiler/single-api" },
            { text: "Catalog (datasets.yaml)", link: "/tiler/catalog" },
            { text: "Time resolution", link: "/tiler/time" },
            { text: "Request rewriting", link: "/tiler/requests" },
            { text: "Readers", link: "/tiler/readers" },
            { text: "Dataset-specific fixes", link: "/tiler/fixes" },
            { text: "Application", link: "/tiler/app" },
            { text: "Lambda handler and image", link: "/tiler/lambda" },
            { text: "Infrastructure (OpenTofu)", link: "/tiler/infrastructure" },
            { text: "CloudFront", link: "/tiler/cloudfront" },
            { text: "Lookup cache", link: "/tiler/lookup-cache" },
            { text: "Cost guard", link: "/tiler/guard" },
            { text: "Evaluation: tile cache", link: "/tiler/tile-cache-evaluation" },
            { text: "Evaluation: Icechunk store", link: "/tiler/icechunk-evaluation" },
            { text: "Evaluation: zip package size", link: "/tiler/package-size-evaluation" },
            { text: "Running and testing", link: "/tiler/operations" },
            { text: "Tiler glossary", link: "/tiler/glossary" },
          ],
        },
        {
          text: "Build, deploy, test",
          items: [
            { text: "Overview", link: "/build/" },
            { text: "Vendored bundle", link: "/build/vendor" },
            { text: "Local development", link: "/build/local" },
            { text: "Deployment (AWS)", link: "/build/deploy" },
            { text: "Website and tiler together", link: "/build/complete" },
            { text: "Benchmark", link: "/build/benchmark" },
            { text: "UI test", link: "/build/ui-test" },
            { text: "Documentation site", link: "/build/docs-site" },
          ],
        },
        {
          text: "Old vs new renderer",
          items: [
            { text: "Overview", link: "/comparison/" },
            { text: "Reading COGs", link: "/comparison/reading" },
            { text: "Coloring", link: "/comparison/coloring" },
            { text: "Views and compositing", link: "/comparison/views" },
            { text: "Basemaps and image services", link: "/comparison/services" },
            { text: "Performance", link: "/comparison/performance" },
            { text: "Migration report (PR write-up)", link: "/deck-gl-raster" },
            { text: "Benchmark results (2026-10-10)", link: "/benchmarks/2026-10-10" },
            { text: "Benchmark results: v0.7 vs v0.8", link: "/benchmarks/2026-11-04" },
            { text: "Benchmark results: one API", link: "/benchmarks/2026-12-02" },
            { text: "Benchmark results: random places", link: "/benchmarks/2026-12-16" },
            { text: "Benchmark results: before 0.9.0", link: "/benchmarks/2026-12-22" },
          ],
        },
      ],
    },
    // A fixed system font: mermaid sizes boxes with the font it measures, and
    // the theme's web font loading later would overflow them.
    // mermaid imports fastdom (CommonJS only) by default export; withMermaid
    // pre-bundles only its own fixed list of CommonJS dependencies.
    vite: { optimizeDeps: { include: ["fastdom", "fastdom/extensions/fastdom-promised.js"] } },
    mermaid: { fontFamily: "Arial, Helvetica, sans-serif", flowchart: { padding: 12 } },
  }),
);
