import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { parseIngredientLine } from '../utils/recipeDisplay';
import { buildIngredientLookup, preferredUnitUpdate } from '../utils/ingredientMatching';
import { localizedName, unitLabel } from '../utils/localized';
import { CloseGlyph } from './icons/uiIcons';
import { ArrowSquareOut } from '@phosphor-icons/react/dist/csr/ArrowSquareOut';
import { ingredientCatalogUrl } from '../utils/catalogLinks';
import { pillStyle } from '../utils/colorContrast';

const emptyLine = () => ({ quantity: '', unit: '', unitAuto: false, name: '', note: '' });

// "Zwiebeln, in Ringe geschnitten" -> name "Zwiebeln", note "in Ringe geschnitten":
// preparation belongs on the recipe line, not in the shared ingredient name.
function splitNote(name) {
  const comma = name.indexOf(',');
  if (comma === -1) return { name: name.trim(), note: '' };
  return { name: name.slice(0, comma).trim(), note: name.slice(comma + 1).trim() };
}

function recipeToForm(recipe, draft, units, lookupIngredient) {
  if (!recipe && draft) {
    // A just-extracted (not yet saved) recipe from photo/text/URL import --
    // ingredient_lines are plain text, same shape the "paste ingredient
    // list" importer already parses, so it's reused here rather than
    // making the backend guess unit IDs.
    const lines = (draft.ingredient_lines || [])
      .map((line) => parseIngredientLine(line, units))
      .filter(Boolean)
      .map((p) => {
        const { name, note } = splitNote(p.name);
        // "2 Eier" -> "2 Stk Eier" when Eier's preferred unit is Stück.
        const preferred = p.unit === null && p.quantity !== null ? lookupIngredient(name)?.preferred_unit : null;
        return {
          quantity: p.quantity ?? '', unit: p.unit ?? (preferred ? String(preferred) : ''), unitAuto: !!preferred, name, note,
        };
      });
    return {
      title: draft.title || '',
      description: draft.description || '',
      servings: draft.servings || 2,
      prep_time: draft.prep_time ?? '',
      cook_time: draft.cook_time ?? '',
      source: draft.source || '',
      source_type: draft.source_type || 'manual',
      notes: draft.notes || '',
      instructions: draft.instructions || '',
      categories: draft.category_id ? [draft.category_id] : [],
      labels: [],
      lines: lines.length ? lines : [emptyLine()],
    };
  }
  if (!recipe) {
    return {
      title: '', description: '', servings: 2, prep_time: '', cook_time: '', source: '', source_type: 'manual',
      notes: '', instructions: '', categories: [], labels: [], lines: [emptyLine()],
    };
  }
  return {
    title: recipe.title,
    description: recipe.description,
    servings: recipe.servings,
    prep_time: recipe.prep_time ?? '',
    cook_time: recipe.cook_time ?? '',
    source: recipe.source,
    source_type: recipe.source_type || 'manual',
    notes: recipe.notes,
    instructions: recipe.instructions,
    categories: recipe.categories,
    labels: recipe.labels,
    lines: recipe.ingredients.length
      ? recipe.ingredients.map((i) => ({
        quantity: i.quantity ?? '', unit: i.unit ?? '', name: i.ingredient_name, note: i.note,
      }))
      : [emptyLine()],
  };
}

const inputClass = 'px-3 py-2 border border-gray-300 rounded-lg';

export default function RecipeForm({ recipe, draft, units, categories, labels, ingredients, onSave, onCancel }) {
  const { t, i18n } = useTranslation();
  const lookupIngredient = useMemo(() => buildIngredientLookup(ingredients), [ingredients]);
  const [form, setForm] = useState(() => recipeToForm(recipe, draft, units, lookupIngredient));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const set = (field, value) => setForm((f) => ({ ...f, [field]: value }));

  const toggleId = (field, id) => setForm((f) => ({
    ...f,
    [field]: f[field].includes(id) ? f[field].filter((x) => x !== id) : [...f[field], id],
  }));

  const updateLine = (index, field, value) => setForm((f) => ({
    ...f,
    lines: f.lines.map((line, i) => (i === index ? { ...line, [field]: value } : line)),
  }));

  // Typing an ingredient pre-selects its preferred unit (see preferredUnitUpdate).
  const updateLineName = (index, name) => setForm((f) => ({
    ...f,
    lines: f.lines.map((line, i) => (i === index
      ? { ...line, name, ...preferredUnitUpdate(name, line.unit, line.unitAuto, lookupIngredient) }
      : line)),
  }));

  const removeLine = (index) => setForm((f) => ({
    ...f,
    lines: f.lines.length > 1 ? f.lines.filter((_, i) => i !== index) : [emptyLine()],
  }));

  const handleSubmit = async (e) => {
    e.preventDefault();
    setSaving(true);
    setError('');
    try {
      await onSave({
        title: form.title,
        description: form.description,
        servings: Number(form.servings) || 1,
        prep_time: form.prep_time === '' ? null : Number(form.prep_time),
        cook_time: form.cook_time === '' ? null : Number(form.cook_time),
        source: form.source,
        source_type: form.source_type,
        notes: form.notes,
        instructions: form.instructions,
        categories: form.categories,
        labels: form.labels,
        ingredients: form.lines
          .filter((l) => l.name.trim())
          .map((l) => ({
            ingredient_name: l.name.trim(),
            quantity: l.quantity === '' ? null : l.quantity,
            unit: l.unit === '' ? null : Number(l.unit),
            note: l.note,
          })),
      });
    } catch (err) {
      console.error('Error saving recipe:', err);
      setError(t('recipes.saveFailed'));
      setSaving(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <h3 className="text-xl font-semibold">
        {recipe ? t('recipes.editTitle') : draft ? t('recipes.importReviewTitle') : t('recipes.newTitle')}
      </h3>
      {draft && <p className="text-sm text-amber-700 -mt-3">{t('recipes.importReviewHint')}</p>}

      <input
        type="text"
        placeholder={t('recipes.titlePlaceholder')}
        value={form.title}
        onChange={(e) => set('title', e.target.value)}
        className={`w-full ${inputClass}`}
        required
      />

      <textarea
        placeholder={t('recipes.descriptionPlaceholder')}
        value={form.description}
        onChange={(e) => set('description', e.target.value)}
        rows={2}
        className={`w-full ${inputClass}`}
      />

      <div className="flex flex-wrap gap-4">
        <label className="text-sm text-gray-600">
          {t('recipes.servingsLabel')}
          <input type="number" min="1" value={form.servings} onChange={(e) => set('servings', e.target.value)} className={`block w-24 mt-1 ${inputClass}`} />
        </label>
        <label className="text-sm text-gray-600">
          {t('recipes.prepTimeLabel')}
          <input type="number" min="0" value={form.prep_time} onChange={(e) => set('prep_time', e.target.value)} className={`block w-24 mt-1 ${inputClass}`} />
        </label>
        <label className="text-sm text-gray-600">
          {t('recipes.cookTimeLabel')}
          <input type="number" min="0" value={form.cook_time} onChange={(e) => set('cook_time', e.target.value)} className={`block w-24 mt-1 ${inputClass}`} />
        </label>
      </div>

      {categories.length > 0 && (
        <div>
          <p className="text-sm text-gray-600 mb-1">{t('recipes.categoriesLabel')}</p>
          <div className="flex flex-wrap gap-2">
            {categories.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => toggleId('categories', c.id)}
                className={`px-3 py-1 rounded-full text-sm border ${form.categories.includes(c.id) ? 'bg-eucalyptus-300 text-gray-900 border-eucalyptus-300 dark:bg-eucalyptus-700 dark:text-white dark:border-eucalyptus-500' : 'bg-white text-gray-700 border-gray-300'}`}
              >
                {localizedName(c, i18n.language)}
              </button>
            ))}
          </div>
        </div>
      )}

      {labels.length > 0 && (
        <div>
          <p className="text-sm text-gray-600 mb-1">{t('recipes.labelsLabel')}</p>
          <div className="flex flex-wrap gap-2">
            {labels.map((l) => {
              const on = form.labels.includes(l.id);
              return (
                <button
                  key={l.id}
                  type="button"
                  onClick={() => toggleId('labels', l.id)}
                  style={on ? { ...pillStyle(l.color_hex), borderColor: l.color_hex } : { borderColor: l.color_hex }}
                  className={`px-3 py-1 rounded-full text-sm border ${on ? '' : 'bg-white text-gray-700'}`}
                >
                  {localizedName(l, i18n.language)}
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div>
        <p className="text-sm text-gray-600 mb-1">{t('recipes.ingredientsLabel')}</p>
        <datalist id="ingredient-suggestions">
          {ingredients.map((i) => <option key={i.id} value={i.name} />)}
        </datalist>
        <div className="space-y-2">
          {form.lines.map((line, index) => (
            <div key={index} className="flex flex-wrap gap-2 items-center">
              <input
                type="number" step="any" min="0"
                placeholder={t('recipes.quantityPlaceholder')}
                value={line.quantity}
                onChange={(e) => updateLine(index, 'quantity', e.target.value)}
                className={`w-20 ${inputClass}`}
              />
              <select value={line.unit} onChange={(e) => setForm((f) => ({ ...f, lines: f.lines.map((l, i) => (i === index ? { ...l, unit: e.target.value, unitAuto: false } : l)) }))} className={`w-24 ${inputClass}`}>
                <option value="">{t('recipes.noUnit')}</option>
                {units.map((u) => <option key={u.id} value={u.id}>{unitLabel(u, i18n.language)}</option>)}
              </select>
              <input
                type="text" list="ingredient-suggestions"
                placeholder={t('recipes.ingredientPlaceholder')}
                value={line.name}
                onChange={(e) => updateLineName(index, e.target.value)}
                className={`flex-1 min-w-32 ${inputClass}`}
              />
              <input
                type="text"
                placeholder={t('recipes.noteHint')}
                value={line.note}
                onChange={(e) => updateLine(index, 'note', e.target.value)}
                className={`w-36 ${inputClass}`}
              />
              {(() => {
                // Known catalogue ingredient: open it in a new tab, so unsaved edits here stay.
                const known = lookupIngredient(line.name);
                return known ? (
                  <a
                    href={ingredientCatalogUrl(known.id, known.name)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="icon-btn hover:text-eucalyptus-600"
                    title={t('recipes.openInCatalog')}
                    aria-label={t('recipes.openInCatalog')}
                  >
                    <ArrowSquareOut weight="bold" size="1em" aria-hidden="true" />
                  </a>
                ) : <span className="icon-btn invisible" aria-hidden="true" />;
              })()}
              <button type="button" onClick={() => removeLine(index)} className="icon-btn hover:text-red-600" aria-label={t('recipes.removeLine')}><CloseGlyph /></button>
            </div>
          ))}
        </div>
        <button type="button" onClick={() => setForm((f) => ({ ...f, lines: [...f.lines, emptyLine()] }))} className="text-sm text-eucalyptus-600 mt-2">
          + {t('recipes.addIngredient')}
        </button>
      </div>

      <textarea
        placeholder={t('recipes.instructionsPlaceholder')}
        value={form.instructions}
        onChange={(e) => set('instructions', e.target.value)}
        rows={6}
        className={`w-full ${inputClass}`}
      />

      <div className="flex flex-wrap gap-2">
        <input
          type="text"
          placeholder={t('recipes.sourcePlaceholder')}
          value={form.source}
          onChange={(e) => set('source', e.target.value)}
          className={`flex-1 min-w-48 ${inputClass}`}
        />
        <select value={form.source_type} onChange={(e) => set('source_type', e.target.value)} className={inputClass}>
          <option value="manual">{t('recipes.sourceTypeManual')}</option>
          <option value="website">{t('recipes.sourceTypeWebsite')}</option>
          <option value="photo">{t('recipes.sourceTypePhoto')}</option>
          <option value="text">{t('recipes.sourceTypeText')}</option>
          <option value="social">{t('recipes.sourceTypeSocial')}</option>
        </select>
      </div>

      <textarea
        placeholder={t('recipes.notesPlaceholder')}
        value={form.notes}
        onChange={(e) => set('notes', e.target.value)}
        rows={3}
        className={`w-full ${inputClass}`}
      />

      {error && <p className="text-sm text-red-600">{error}</p>}

      <div className="flex gap-3">
        <button type="submit" disabled={saving} className="btn btn-md btn-primary text-white dark:hover:bg-eucalyptus-600 disabled:opacity-50">
          {t('recipes.save')}
        </button>
        <button type="button" onClick={onCancel} className="btn btn-md btn-secondary text-gray-700 hover:bg-gray-300">
          {t('recipes.cancel')}
        </button>
      </div>
    </form>
  );
}
