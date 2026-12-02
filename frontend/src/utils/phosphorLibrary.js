// Phosphor icons picked in the icon picker (task/category icons) are loaded
// one by one -- a few KB each -- never as the whole ~1500-icon library:
// showing a task's ToiletPaper on the Dashboard used to pull in ~6 MB.
//
// phosphorIconLoaders.js maps every icon name to a lazy import of its own
// file (Vite emits one small chunk per icon); that map is itself a lazy chunk
// (~30 KB gzipped) so it stays out of the main bundle. Nothing imports the
// package index any more: Rollup would then share every icon file between the
// index chunk and the per-icon chunks, and the picker would fetch ~1500 files.
// (The package index also exports ~19 legacy alias names, e.g. Activity, that
// have no file of their own; they're left out of the picker and render as
// unknown -- none were in use when this changed, 2026-12-01.)

let loadersPromise = null;
const loadLoaders = () => {
  if (!loadersPromise) loadersPromise = import('./phosphorIconLoaders').then((mod) => mod.default);
  return loadersPromise;
};

const loadedIcons = new Map(); // name -> component, or null for an unknown name
const pendingIcons = new Map();

// Every pickable icon name, A-Z (for the picker's search/grid).
export function loadPhosphorIconNames() {
  return loadLoaders().then((loaders) => Object.keys(loaders).sort());
}

// The icon's component if already loaded, null if known not to exist,
// undefined if not loaded yet.
export function loadedPhosphorIcon(name) {
  return loadedIcons.get(name);
}

export function loadPhosphorIcon(name) {
  if (loadedIcons.has(name)) return Promise.resolve(loadedIcons.get(name));
  if (!pendingIcons.has(name)) {
    pendingIcons.set(name, loadLoaders()
      .then((loaders) => (loaders[name] ? loaders[name]().then((mod) => mod[name] ?? null) : null))
      .catch(() => null)
      .then((component) => {
        loadedIcons.set(name, component);
        return component;
      }));
  }
  return pendingIcons.get(name);
}

// Curated keys are lowercase ("cleaning"); picked Phosphor names are PascalCase ("Vacuum").
export function isPhosphorName(icon) {
  return typeof icon === 'string' && /^[A-Z]/.test(icon);
}
