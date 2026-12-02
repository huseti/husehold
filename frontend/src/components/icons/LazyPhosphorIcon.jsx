import { useEffect, useState } from 'react';
import { loadPhosphorIcon, loadedPhosphorIcon } from '../../utils/phosphorLibrary';

// Renders any Phosphor icon by name, loading just that one icon on first use
// (not the whole library -- see loadPhosphorIcon). Until it's loaded an empty
// 1em box keeps the layout stable; an unknown name shows `fallback`.
export default function LazyPhosphorIcon({ name, fallback = null, className = '', ...props }) {
  // undefined = not loaded yet, null = unknown name, else the component.
  const [loaded, setLoaded] = useState(() => ({ name, component: loadedPhosphorIcon(name) }));
  const component = loaded.name === name ? loaded.component : loadedPhosphorIcon(name);

  useEffect(() => {
    if (component !== undefined) return undefined;
    let cancelled = false;
    loadPhosphorIcon(name).then((c) => { if (!cancelled) setLoaded({ name, component: c }); });
    return () => { cancelled = true; };
  }, [name, component]);

  const Component = component;
  if (Component) return <Component weight="fill" size="1em" className={className} aria-hidden="true" {...props} />;
  if (component === null && fallback) return fallback;
  return <span className={`inline-block ${className}`} style={{ width: '1em', height: '1em' }} aria-hidden="true" />;
}
