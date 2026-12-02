// Lazy loader per Phosphor icon file, keyed by icon name. Kept in its own
// module (imported dynamically by phosphorLibrary.js) because the map itself
// -- ~1500 entries -- would otherwise add ~240 KB to the main bundle.
const modules = import.meta.glob('../../node_modules/@phosphor-icons/react/dist/csr/*.mjs');

const loaders = {};
for (const [path, load] of Object.entries(modules)) {
  loaders[path.slice(path.lastIndexOf('/') + 1, -'.mjs'.length)] = load;
}

export default loaders;
