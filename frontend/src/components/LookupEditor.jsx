import { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { CloseGlyph } from './icons/uiIcons';
import IconPickerModal from './IconPickerModal';

// Generic inline editor for the small config-editable lookup tables
// (labels, meal categories, units, ingredients). Each row saves on change
// (checkbox/color) or blur (text/number); `fields` describes the columns:
// { key, labelKey, type: 'text' | 'number' | 'color' | 'checkbox', className? }.
// Optional: renderExtra(item, reload) adds content under a row; changing
// reloadKey reloads the list (e.g. after a merge changed it from outside).
// filter: { key, options: [{ value, label }], defaultValue } -- a select next
//   to the search that narrows the list server-side (?key=value; '' = all).
// initialSearch / defaultOpen / highlightId: deep-link entry (open the
//   section, pre-fill the search, mark and scroll to one row).

function errorMessage(error, t) {
  if (error.response?.status === 409) return t('recipeConfig.inUse');
  const data = error.response?.data;
  const first = data && typeof data === 'object' ? Object.values(data).flat()[0] : null;
  return typeof first === 'string' ? first : t('recipeConfig.saveFailed');
}

// A colored round icon preview that opens the icon picker on click.
function IconField({ field, value, color, onChange }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const Icon = field.IconComponent;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        title={t('iconPicker.change')}
        aria-label={t('iconPicker.change')}
        className="w-9 h-9 rounded-full flex items-center justify-center text-white flex-shrink-0 hover:ring-2 hover:ring-eucalyptus-300"
        style={{ backgroundColor: color || '#9e9e9e' }}
      >
        <Icon icon={value} />
      </button>
      {open && (
        <IconPickerModal
          value={value}
          suggestions={field.suggestions || []}
          suggestionLabel={field.suggestionLabel}
          renderSuggestion={(key) => <Icon icon={key} />}
          onSelect={onChange}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function Row({ item, fields, onUpdate, onDelete, extra, highlighted = false }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(item);
  const [error, setError] = useState('');
  const rowRef = useRef(null);

  useEffect(() => {
    if (highlighted) rowRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [highlighted]);

  useEffect(() => setDraft(item), [item]);

  const save = async (changes) => {
    setError('');
    try {
      await onUpdate(item.id, changes);
    } catch (err) {
      setDraft(item);
      setError(errorMessage(err, t));
    }
  };

  const remove = async () => {
    setError('');
    try {
      await onDelete(item.id);
    } catch (err) {
      setError(errorMessage(err, t));
    }
  };

  return (
    <div ref={rowRef} className={highlighted ? 'rounded-lg ring-2 ring-eucalyptus-400 bg-eucalyptus-50 px-2 -mx-2' : ''}>
      <div className="flex flex-wrap items-center gap-2 py-1">
        {fields.map((field, index) => {
          if (field.type === 'checkbox') {
            return (
              <label key={index} className="flex items-center gap-1 text-sm text-gray-600">
                <input
                  type="checkbox"
                  checked={!!draft[field.key]}
                  onChange={(e) => { setDraft({ ...draft, [field.key]: e.target.checked }); save({ [field.key]: e.target.checked }); }}
                />
                {t(field.labelKey)}
              </label>
            );
          }
          if (field.type === 'color') {
            return (
              <input
                key={index}
                type="color"
                value={draft[field.key]}
                onChange={(e) => setDraft({ ...draft, [field.key]: e.target.value })}
                onBlur={() => draft[field.key] !== item[field.key] && save({ [field.key]: draft[field.key] })}
                className="w-9 h-9 p-0 border border-gray-300 rounded-lg cursor-pointer"
              />
            );
          }
          if (field.type === 'select') {
            return (
              <select
                key={index}
                value={draft[field.key] ?? ''}
                onChange={(e) => {
                  const raw = e.target.value;
                  const value = raw === '' ? null : field.valueType === 'string' ? raw : Number(raw);
                  setDraft({ ...draft, [field.key]: value });
                  save({ [field.key]: value });
                }}
                className={`px-3 py-1.5 border border-gray-300 rounded-lg ${field.className || ''}`}
              >
                {field.valueType !== 'string' && <option value="">{t(field.emptyLabelKey || 'recipeConfig.none')}</option>}
                {field.options.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            );
          }
          if (field.type === 'icon') {
            return (
              <IconField
                key={index}
                field={field}
                value={draft[field.key]}
                color={draft[field.colorKey]}
                onChange={(value) => { setDraft({ ...draft, [field.key]: value }); save({ [field.key]: value }); }}
              />
            );
          }
          return (
            <input
              key={index}
              type={field.type}
              value={draft[field.key] ?? ''}
              placeholder={t(field.labelKey)}
              onChange={(e) => setDraft({ ...draft, [field.key]: e.target.value })}
              onBlur={() => String(draft[field.key] ?? '') !== String(item[field.key] ?? '') && save({ [field.key]: draft[field.key] })}
              className={`px-3 py-1.5 border border-gray-300 rounded-lg ${field.className || 'flex-1 min-w-28'}`}
            />
          );
        })}
        <button onClick={remove} className="icon-btn hover:text-red-600" aria-label={t('recipeConfig.delete')}><CloseGlyph /></button>
      </div>
      {extra}
      {error && <p className="text-sm text-red-600 pb-1">{error}</p>}
    </div>
  );
}

export default function LookupEditor({
  titleKey, service, fields, newItemDefaults, searchable = false, onChanged, renderExtra, reloadKey = 0,
  filter = null, initialSearch = '', defaultOpen = false, highlightId = null,
}) {
  const { t } = useTranslation();
  const [items, setItems] = useState([]);
  const [newItem, setNewItem] = useState(newItemDefaults);
  const [search, setSearch] = useState(initialSearch);
  const [filterValue, setFilterValue] = useState(filter?.defaultValue ?? '');
  const detailsRef = useRef(null);
  useEffect(() => {
    if (defaultOpen && detailsRef.current) detailsRef.current.open = true;
  }, [defaultOpen]);
  const [error, setError] = useState('');
  const [total, setTotal] = useState(null);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);

  // The API paginates (100 per page), so lists are loaded page by page.
  // Searchable lists (ingredients) filter server-side as well.
  const fetchPage = (pageNumber) => service.getAll({
    ...(searchable && search.trim() ? { q: search.trim() } : {}),
    ...(filter && filterValue ? { [filter.key]: filterValue } : {}),
    page: pageNumber,
  });

  // Deleting shifts every later entry one slot forward on the server, so
  // page N+1 would skip entries. Count deletions since the last full load.
  const [removedSinceLoad, setRemovedSinceLoad] = useState(0);

  const load = async () => {
    const response = await fetchPage(1);
    setItems(response.data.results || []);
    setTotal(response.data.count ?? null);
    setPage(1);
    setHasMore(Boolean(response.data.next));
    setRemovedSinceLoad(0);
  };

  const loadMore = async () => {
    setLoadingMore(true);
    try {
      const nextPage = page + 1;
      let response;
      if (removedSinceLoad > 0) {
        // Pages have shifted: re-fetch everything up to nextPage instead of
        // appending, so no entry falls into the gap.
        const all = [];
        for (let p = 1; p <= nextPage; p += 1) {
          response = await fetchPage(p);
          all.push(...(response.data.results || []));
          if (!response.data.next) break;
        }
        setItems(all);
        setRemovedSinceLoad(0);
      } else {
        response = await fetchPage(nextPage);
        setItems((list) => {
          const seen = new Set(list.map((i) => i.id));
          return [...list, ...(response.data.results || []).filter((i) => !seen.has(i.id))];
        });
      }
      setTotal(response.data.count ?? null);
      setPage(nextPage);
      setHasMore(Boolean(response.data.next));
    } catch (err) {
      console.error('Error loading more config items:', err);
    } finally {
      setLoadingMore(false);
    }
  };

  useEffect(() => {
    const timer = setTimeout(() => {
      load().catch((err) => console.error('Error loading config list:', err));
    }, searchable ? 250 : 0);
    return () => clearTimeout(timer);
  }, [search, reloadKey, filterValue]);

  const handleUpdate = async (id, changes) => {
    const response = await service.update(id, changes);
    setItems((list) => list.map((i) => (i.id === id ? response.data : i)));
    onChanged?.();
  };

  const handleDelete = async (id) => {
    await service.delete(id);
    setItems((list) => list.filter((i) => i.id !== id));
    setTotal((n) => (n == null ? n : n - 1));
    setRemovedSinceLoad((n) => n + 1);
    onChanged?.();
  };

  const handleAdd = async (e) => {
    e.preventDefault();
    setError('');
    try {
      await service.create(newItem);
      setNewItem(newItemDefaults);
      await load();
      onChanged?.();
    } catch (err) {
      setError(errorMessage(err, t));
    }
  };

  return (
    <details ref={detailsRef} className="border-t py-3">
      <summary className="cursor-pointer font-medium">{t(titleKey)} <span className="text-sm text-gray-400">({total ?? items.length})</span></summary>
      <div className="mt-3">
        {(searchable || filter) && (
          <div className="flex flex-wrap gap-2 mb-2">
            {searchable && (
              <input
                type="search"
                placeholder={t('recipeConfig.search')}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="flex-1 min-w-40 px-3 py-1.5 border border-gray-300 rounded-lg"
              />
            )}
            {filter && (
              <select
                value={filterValue}
                onChange={(e) => setFilterValue(e.target.value)}
                aria-label={t('recipeConfig.filter')}
                className="px-3 py-1.5 border border-gray-300 rounded-lg"
              >
                {filter.options.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            )}
          </div>
        )}
        <div className={searchable ? 'max-h-80 overflow-y-auto' : ''}>
          {items.map((item) => (
            <Row
              key={item.id} item={item} fields={fields} onUpdate={handleUpdate} onDelete={handleDelete}
              extra={renderExtra?.(item, load)} highlighted={item.id === highlightId}
            />
          ))}
        </div>
        {hasMore && (
          <button
            type="button"
            onClick={loadMore}
            disabled={loadingMore}
            className="btn btn-sm mt-2 border border-gray-300 rounded-lg px-3 py-1.5 disabled:opacity-50"
          >
            {t('recipeConfig.loadMore')}
          </button>
        )}

        <form onSubmit={handleAdd} className="flex flex-wrap items-center gap-2 mt-3 pt-3 border-t border-dashed">
          {fields.filter((f) => f.type !== 'checkbox').map((field, index) => (
            field.type === 'icon' ? (
              <IconField
                key={index}
                field={field}
                value={newItem[field.key]}
                color={newItem[field.colorKey]}
                onChange={(value) => setNewItem({ ...newItem, [field.key]: value })}
              />
            ) : field.type === 'color' ? (
              <input
                key={index}
                type="color"
                value={newItem[field.key]}
                onChange={(e) => setNewItem({ ...newItem, [field.key]: e.target.value })}
                className="w-9 h-9 p-0 border border-gray-300 rounded-lg cursor-pointer"
              />
            ) : field.type === 'select' ? (
              <select
                key={index}
                value={newItem[field.key] ?? ''}
                onChange={(e) => {
                  const raw = e.target.value;
                  setNewItem({ ...newItem, [field.key]: raw === '' ? null : field.valueType === 'string' ? raw : Number(raw) });
                }}
                className={`px-3 py-1.5 border border-gray-300 rounded-lg ${field.className || ''}`}
              >
                {field.valueType !== 'string' && <option value="">{t(field.emptyLabelKey || 'recipeConfig.none')}</option>}
                {field.options.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
              </select>
            ) : (
              <input
                key={index}
                type={field.type}
                value={newItem[field.key] ?? ''}
                placeholder={t(field.labelKey)}
                onChange={(e) => setNewItem({ ...newItem, [field.key]: e.target.value })}
                className={`px-3 py-1.5 border border-gray-300 rounded-lg ${field.className || 'flex-1 min-w-28'}`}
                required={field.key === 'name' || field.key === 'name_de' || field.key === 'text'}
              />
            )
          ))}
          <button type="submit" className="btn btn-sm btn-primary text-white dark:hover:bg-eucalyptus-600">
            {t('recipeConfig.add')}
          </button>
        </form>
        {error && <p className="text-sm text-red-600 mt-1">{error}</p>}
      </div>
    </details>
  );
}
