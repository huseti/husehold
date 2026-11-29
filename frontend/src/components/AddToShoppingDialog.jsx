import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { shoppingListService, unitService, recipeService } from '../services/api';
import { unitLabel } from '../utils/localized';
import { mealName } from '../utils/taskDisplay';
import { CloseGlyph } from './icons/uiIcons';
import { useSheetDismiss } from '../hooks/useSheetDismiss';

// "Add ingredients to a shopping list": one block per dish (so each dish can
// be skipped as a whole), one checkbox per ingredient (staples such as salt
// start unticked). Used for a whole week of the cooking plan and for a
// single recipe. `dishes` come from the API's shopping preview /
// recipe shopping-lines: [{ key, recipe_title, servings, lines: [...] }].
export default function AddToShoppingDialog({ dishes: initialDishes, onClose, onDone }) {
  const { t, i18n } = useTranslation();
  const sheetRef = useSheetDismiss(onClose);
  const [dishes, setDishes] = useState(initialDishes);
  const [lists, setLists] = useState([]);
  const [units, setUnits] = useState([]);
  const [listId, setListId] = useState('');
  const [rescaling, setRescaling] = useState({});
  // A dish already sent to a list before is left unticked -- shown as
  // "already on the list" instead of being silently added again -- but can
  // still be ticked back on to add it (or a changed quantity) once more.
  const [dishOn, setDishOn] = useState(() => Object.fromEntries(dishes.map((d) => [d.key, !d.already_added])));
  const [lineOn, setLineOn] = useState(() => Object.fromEntries(
    dishes.flatMap((d) => d.lines.map((line, i) => [`${d.key}:${i}`, !line.excluded_by_default])),
  ));
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    Promise.all([shoppingListService.getAll(), unitService.getAll()])
      .then(([listRes, unitRes]) => {
        const loaded = listRes.data.results || [];
        setLists(loaded);
        setUnits(unitRes.data.results || []);
        setListId((loaded.find((l) => l.is_favorite_for_cooking_plan) || loaded[0])?.id ?? '');
      })
      .catch((err) => console.error('Error loading shopping lists:', err));
  }, []);

  const selectedLines = dishes.flatMap((d) => (dishOn[d.key]
    ? d.lines.filter((_, i) => lineOn[`${d.key}:${i}`]).map((line) => ({
      ingredient: line.ingredient, title: line.ingredient_name, quantity: line.quantity, unit: line.unit,
    }))
    : []));

  const includedEntryIds = dishes.filter((d) => dishOn[d.key] && d.entry).map((d) => d.entry);

  const handleAdd = async () => {
    setBusy(true);
    setError('');
    try {
      const response = await shoppingListService.addIngredients(listId, selectedLines, includedEntryIds);
      setResult(response.data);
      onDone?.();
    } catch (err) {
      console.error('Error adding ingredients:', err);
      setError(t('shoppingDialog.failed'));
    } finally {
      setBusy(false);
    }
  };

  const describe = (line) => {
    const amount = line.quantity !== null ? `${Number(line.quantity)} ${unitLabel(units.find((u) => u.id === line.unit), i18n.language)}`.trim() : '';
    return `${amount} ${line.ingredient_name}`.trim();
  };

  const changeServings = async (dish, nextServings) => {
    if (nextServings < 1 || !dish.recipe) return;
    setRescaling((r) => ({ ...r, [dish.key]: true }));
    try {
      const response = await recipeService.shoppingLines(dish.recipe, nextServings);
      setDishes((list) => list.map((d) => (d.key === dish.key ? { ...d, servings: nextServings, lines: response.data.lines } : d)));
    } catch (err) {
      console.error('Error rescaling ingredients:', err);
    } finally {
      setRescaling((r) => ({ ...r, [dish.key]: false }));
    }
  };

  return (
    <div className="modal-backdrop fixed inset-0 z-50 bg-black/40 overflow-y-auto p-4" onClick={onClose}>
      <div ref={sheetRef} className="modal-panel bg-white rounded-xl shadow-xl max-w-xl mx-auto my-8 p-6" onClick={(e) => e.stopPropagation()}>
        <div className="flex justify-between items-start mb-4">
          <h3 className="text-xl font-semibold">{t('shoppingDialog.title')}</h3>
          <button onClick={onClose} className="icon-btn text-xl hover:text-gray-700" aria-label={t('recipes.close')}><CloseGlyph /></button>
        </div>

        {result ? (
          <div>
            <p className="text-green-700 mb-4">{t('shoppingDialog.result', result)}</p>
            <button onClick={onClose} className="btn btn-md btn-secondary text-gray-700 hover:bg-gray-300">{t('recipes.close')}</button>
          </div>
        ) : (
          <>
            <label className="block text-sm text-gray-600 mb-4">
              {t('shoppingDialog.list')}
              <select value={listId} onChange={(e) => setListId(e.target.value)} className="block mt-1 px-3 py-2 border border-gray-300 rounded-lg">
                {lists.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
              </select>
            </label>

            <div className="space-y-4">
              {dishes.map((d) => (
                <div key={d.key} className="border rounded-lg p-3">
                  <label className="flex items-center gap-2 font-medium">
                    <input
                      type="checkbox"
                      checked={dishOn[d.key]}
                      onChange={(e) => setDishOn({ ...dishOn, [d.key]: e.target.checked })}
                    />
                    <span>{d.recipe_title}</span>
                    {d.recipe ? (
                      <span className="flex items-center gap-1 text-sm font-normal text-gray-400">
                        <button
                          type="button"
                          onClick={(e) => { e.preventDefault(); e.stopPropagation(); changeServings(d, d.servings - 1); }}
                          disabled={rescaling[d.key] || d.servings <= 1}
                          className="w-6 h-6 rounded-lg border border-gray-300 hover:bg-gray-100 disabled:opacity-40"
                          aria-label="-"
                        >
                          −
                        </button>
                        {t('cookingPlan.servingsShort', { count: d.servings })}
                        <button
                          type="button"
                          onClick={(e) => { e.preventDefault(); e.stopPropagation(); changeServings(d, d.servings + 1); }}
                          disabled={rescaling[d.key]}
                          className="w-6 h-6 rounded-lg border border-gray-300 hover:bg-gray-100 disabled:opacity-40"
                          aria-label="+"
                        >
                          +
                        </button>
                      </span>
                    ) : (
                      <span className="text-sm font-normal text-gray-400">{t('cookingPlan.servingsShort', { count: d.servings })}</span>
                    )}
                    <span className="text-sm font-normal text-gray-400">
                      {d.date && `${new Date(`${d.date}T00:00:00`).toLocaleDateString(i18n.language, { weekday: 'short', day: 'numeric', month: 'short' })}`}
                      {d.meal_category_name_de && ` · ${mealName(d, i18n)}`}
                    </span>
                    {d.already_added && (
                      <span className="text-xs bg-green-50 text-green-700 px-2 py-0.5 rounded-full">
                        {t('shoppingDialog.alreadyOnList')}
                      </span>
                    )}
                  </label>
                  {d.lines.length === 0 ? (
                    <p className="text-sm text-gray-400 mt-2 ml-6">{t('shoppingDialog.noIngredients')}</p>
                  ) : (
                    <ul className={`mt-2 ml-6 space-y-1 ${dishOn[d.key] ? '' : 'opacity-40'}`}>
                      {d.lines.map((line, i) => (
                        <li key={i}>
                          <label className="flex items-center gap-2 text-sm">
                            <input
                              type="checkbox"
                              disabled={!dishOn[d.key]}
                              checked={!!lineOn[`${d.key}:${i}`]}
                              onChange={(e) => setLineOn({ ...lineOn, [`${d.key}:${i}`]: e.target.checked })}
                            />
                            <span>{describe(line)}</span>
                            {line.excluded_by_default && <span className="text-xs text-gray-400">({t('shoppingDialog.staple')})</span>}
                          </label>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>

            {error && <p className="text-sm text-red-600 mt-3">{error}</p>}

            <div className="flex gap-3 mt-5">
              <button
                onClick={handleAdd}
                disabled={busy || !listId || selectedLines.length === 0}
                className="btn btn-md btn-primary text-white dark:hover:bg-eucalyptus-600 disabled:opacity-50"
              >
                {t('shoppingDialog.add', { count: selectedLines.length })}
              </button>
              <button onClick={onClose} className="btn btn-md btn-secondary text-gray-700 hover:bg-gray-300">{t('recipes.cancel')}</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
