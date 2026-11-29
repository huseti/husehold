// Icons for search/filter/sort fields (Phosphor, MIT) -- bold magnifier, filled funnel, up/down arrows.
import { MagnifyingGlass } from '@phosphor-icons/react/dist/csr/MagnifyingGlass';
import { Funnel } from '@phosphor-icons/react/dist/csr/Funnel';
import { ArrowsDownUp } from '@phosphor-icons/react/dist/csr/ArrowsDownUp';

export function SearchIcon({ className = '', ...props }) {
  return <MagnifyingGlass weight="bold" size="1em" className={className} aria-hidden="true" {...props} />;
}

export function FilterIcon({ className = '', ...props }) {
  return <Funnel weight="fill" size="1em" className={className} aria-hidden="true" {...props} />;
}

export function SortIcon({ className = '', ...props }) {
  return <ArrowsDownUp weight="bold" size="1em" className={className} aria-hidden="true" {...props} />;
}
