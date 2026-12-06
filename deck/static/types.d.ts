// Ambient types for the page scripts (tsc --checkJs, tsconfig.json): CDN globals and the shared wire unions.
// The page loads these libraries from <script> tags in index.html, not through imports.
declare const Terminal: any;
declare const FitAddon: any;
declare const WebLinksAddon: any;
declare const katex: any;
interface Window { [key: string]: any }
