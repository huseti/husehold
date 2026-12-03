import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import StarRating from './StarRating';
import IngredientText from './IngredientText';
import ExpandIcon from './icons/expandIcon';
import PrintIcon from './icons/printIcon';
import { formatQuantity, scaleQuantity } from '../utils/recipeDisplay';
import { localizedName, unitLabel } from '../utils/localized';
import { asClickableUrl } from '../utils/sourceDisplay';
import { CloseGlyph, ExpandCaret } from './icons/uiIcons';
import { pillStyle } from '../utils/colorContrast';
import { groupByPeriod } from '../utils/historyPeriods';
import { ingredientCatalogUrl } from '../utils/catalogLinks';

const SOURCE_TYPE_KEYS = { manual: 'sourceTypeManual', website: 'sourceTypeWebsite', photo: 'sourceTypePhoto', text: 'sourceTypeText', social: 'sourceTypeSocial' };

const todayIso = () => new Date().toLocaleDateString('sv-SE');

export default function RecipeDetail({
  recipe, labels, categories, units, onAddToShopping, onRate, onClearRating, onLogCooked, onDeleteMeal, onEdit, onDelete, onClose,
}) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  // Jump to the ingredient in the catalogue; this page's entry is first
  // rewritten to /recipes?open=<id>, so Back reopens this very recipe.
  const openInCatalog = (event, line) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return; // new tab etc.: let the browser do it
    event.preventDefault();
    navigate(`/recipes?open=${recipe.id}`, { replace: true });
    navigate(ingredientCatalogUrl(line.ingredient, line.ingredient_name));
  };
  const [servings, setServings] = useState(recipe.servings);
  const [showCookForm, setShowCookForm] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  // Cooking history in three non-overlapping periods, each folded on its own;
  // the newest non-empty one starts open (normally "last month").
  const history = recipe.meal_history;
  const historyGroups = groupByPeriod(history, (e) => e.date_cooked);
  const [openGroups, setOpenGroups] = useState(() => new Set(historyGroups.slice(0, 1).map((g) => g.key)));
  const toggleGroup = (key) => setOpenGroups((prev) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  const [cookDate, setCookDate] = useState(todayIso());
  const [cookServings, setCookServings] = useState(recipe.servings);
  const [cookError, setCookError] = useState('');
  const [askForRating, setAskForRating] = useState(false);

  const ingredientTextProps = { lines: recipe.ingredients, units, fromServings: recipe.servings, toServings: servings };

  const formatDate = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString(i18n.language);

  const openCookForm = () => {
    setCookDate(todayIso());
    setCookServings(servings);
    setCookError('');
    setShowCookForm(true);
  };

  const submitCooked = async (e) => {
    e.preventDefault();
    setCookError('');
    try {
      await onLogCooked({ date_cooked: cookDate, servings_made: Number(cookServings) || 1 });
      setShowCookForm(false);
      // Rating right after cooking is when the opinion is freshest.
      setAskForRating(true);
    } catch (error) {
      console.error('Error logging cooked meal:', error);
      setCookError(t('recipes.cookLogFailed'));
    }
  };

  const rateFromPrompt = (score) => {
    onRate(score);
    setAskForRating(false);
  };

  const recipeLabels = labels.filter((l) => recipe.labels.includes(l.id));
  const recipeCategories = categories.filter((c) => recipe.categories.includes(c.id));

  return (
    <div className="space-y-5 printable">
      <div className="flex justify-between items-start gap-4">
        <h3 className="text-2xl font-bold">{recipe.title}</h3>
        <div className="flex items-center gap-3 print:hidden">
          <button
            onClick={() => window.print()}
            className="text-gray-500 hover:text-gray-800 text-xl p-1"
            title={t('recipes.exportPdf')}
            aria-label={t('recipes.exportPdf')}
          >
            <PrintIcon />
          </button>
          <button
            onClick={() => navigate(`/recipes/${recipe.id}/highlight?servings=${servings}`)}
            className="text-gray-500 hover:text-gray-800 text-xl p-1"
            title={t('recipes.highlightMode')}
            aria-label={t('recipes.highlightMode')}
          >
            <ExpandIcon />
          </button>
          <button onClick={onClose} className="icon-btn text-xl hover:text-gray-700" aria-label={t('recipes.close')}><CloseGlyph /></button>
        </div>
      </div>

      {(recipeCategories.length > 0 || recipeLabels.length > 0) && (
        <div className="flex flex-wrap gap-2">
          {recipeCategories.map((c) => (
            <span key={`c${c.id}`} className="px-3 py-1 rounded-full text-sm bg-eucalyptus-300 text-gray-900 dark:bg-eucalyptus-700 dark:text-white">{localizedName(c, i18n.language)}</span>
          ))}
          {recipeLabels.map((l) => (
            <span key={`l${l.id}`} style={pillStyle(l.color_hex)} className="px-3 py-1 rounded-full text-sm">{localizedName(l, i18n.language)}</span>
          ))}
        </div>
      )}

      {recipe.description && (
        <IngredientText text={recipe.description} {...ingredientTextProps} className="text-gray-600" />
      )}

      <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm text-gray-600">
        {recipe.prep_time !== null && <span>{t('recipes.prepTime', { minutes: recipe.prep_time })}</span>}
        {recipe.cook_time !== null && <span>{t('recipes.cookTime', { minutes: recipe.cook_time })}</span>}
      </div>

      <div className="bg-gray-50 rounded-lg p-4 flex flex-wrap gap-x-8 gap-y-3 print:hidden">
        <div>
          <p className="text-xs uppercase text-gray-500 mb-1">{t('recipes.ratingAverage')}</p>
          {recipe.average_rating !== null ? (
            <span className="flex items-center gap-2">
              <StarRating value={recipe.average_rating} />
              <span className="text-sm text-gray-600">{recipe.average_rating} ({recipe.ratings.length})</span>
            </span>
          ) : (
            <span className="text-sm text-gray-400">{t('recipes.notRatedYet')}</span>
          )}
        </div>
        <div>
          <p className="text-xs uppercase text-gray-500 mb-1">{t('recipes.myRating')}</p>
          <span className="flex items-center gap-2">
            <StarRating value={recipe.my_rating} onChange={onRate} />
            {recipe.my_rating && (
              <button onClick={onClearRating} className="text-xs text-gray-400 hover:text-red-600">{t('recipes.clearRating')}</button>
            )}
          </span>
        </div>
        {recipe.ratings.length > 0 && (
          <div>
            <p className="text-xs uppercase text-gray-500 mb-1">{t('recipes.ratingsByMember')}</p>
            <ul className="text-sm text-gray-700">
              {recipe.ratings.map((r) => (
                <li key={r.id}>{r.rated_by_username}: {r.score}/5</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div>
        <div className="flex items-center gap-3 mb-2">
          <h4 className="font-semibold">{t('recipes.ingredientsLabel')}</h4>
          <span className="flex items-center gap-2 text-sm text-gray-600">
            <button onClick={() => setServings((s) => Math.max(1, s - 1))} className="w-7 h-7 rounded-lg border border-gray-300 hover:bg-gray-100" aria-label="-">−</button>
            <span>{t('recipes.servings', { count: servings })}</span>
            <button onClick={() => setServings((s) => s + 1)} className="w-7 h-7 rounded-lg border border-gray-300 hover:bg-gray-100" aria-label="+">+</button>
          </span>
        </div>
        {recipe.ingredients.length === 0 ? (
          <p className="text-sm text-gray-400">{t('recipes.noIngredients')}</p>
        ) : (
          <ul className="space-y-1">
            {recipe.ingredients.map((line) => {
              const amount = formatQuantity(scaleQuantity(line.quantity, recipe.servings, servings));
              return (
                <li key={line.id}>
                  {amount && <span className="font-medium">{amount} </span>}
                  {line.unit && <span>{unitLabel(units.find((u) => u.id === line.unit), i18n.language)} </span>}
                  <a
                    href={ingredientCatalogUrl(line.ingredient, line.ingredient_name)}
                    onClick={(e) => openInCatalog(e, line)}
                    className="decoration-dotted decoration-gray-400 underline-offset-4 hover:underline hover:text-eucalyptus-700 print:no-underline"
                    title={t('recipes.openInCatalog')}
                  >
                    {line.ingredient_name}
                  </a>
                  {line.note && <span className="text-gray-500">, {line.note}</span>}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {recipe.instructions && (
        <div>
          <h4 className="font-semibold mb-2">{t('recipes.instructionsLabel')}</h4>
          <IngredientText text={recipe.instructions} {...ingredientTextProps} />
        </div>
      )}

      {recipe.notes && (
        <div>
          <h4 className="font-semibold mb-2">{t('recipes.notesLabel')}</h4>
          <IngredientText text={recipe.notes} {...ingredientTextProps} className="text-gray-700" />
        </div>
      )}

      {recipe.source && (
        <p className="text-sm">
          {asClickableUrl(recipe.source) ? (
            <a href={asClickableUrl(recipe.source)} target="_blank" rel="noopener noreferrer" className="text-eucalyptus-600 hover:underline break-all">
              {t('recipes.source')}: {recipe.source}
            </a>
          ) : (
            <span className="text-gray-700">{t('recipes.source')}: {recipe.source}</span>
          )}
        </p>
      )}

      <div className="print:hidden">
        <div className="flex flex-wrap items-center gap-3 mb-2">
          {history.length > 0 ? (
            <button
              onClick={() => setShowHistory((v) => !v)}
              aria-expanded={showHistory}
              className="flex items-center gap-1 font-semibold text-eucalyptus-700 dark:text-eucalyptus-300"
            >
              <ExpandCaret className={`transition-transform ${showHistory ? 'rotate-90' : ''}`} />
              {t('recipes.cookingHistory')}
            </button>
          ) : (
            <h4 className="font-semibold">{t('recipes.cookingHistory')}</h4>
          )}
          <span className="text-sm text-gray-600">
            {recipe.last_cooked_date
              ? t('recipes.lastCooked', { date: formatDate(recipe.last_cooked_date), count: recipe.times_cooked })
              : t('recipes.neverCooked')}
          </span>
          {!showCookForm && (
            <button onClick={openCookForm} className="btn btn-sm btn-primary text-white dark:hover:bg-eucalyptus-600">
              {t('recipes.cookedButton')}
            </button>
          )}
        </div>

        {showCookForm && (
          <form onSubmit={submitCooked} className="bg-gray-50 rounded-lg p-3 flex flex-wrap items-end gap-3 mb-3">
            <label className="text-sm text-gray-600">
              {t('recipes.cookedOn')}
              <input type="date" max={todayIso()} value={cookDate} onChange={(e) => setCookDate(e.target.value)}
                className="block mt-1 px-3 py-1.5 border border-gray-300 rounded-lg" required />
            </label>
            <label className="text-sm text-gray-600">
              {t('recipes.servingsMade')}
              <input type="number" min="1" value={cookServings} onChange={(e) => setCookServings(e.target.value)}
                className="block w-24 mt-1 px-3 py-1.5 border border-gray-300 rounded-lg" required />
            </label>
            <button type="submit" className="btn btn-sm btn-primary text-white dark:hover:bg-eucalyptus-600">{t('recipes.save')}</button>
            <button type="button" onClick={() => setShowCookForm(false)} className="btn btn-sm btn-secondary text-gray-700 hover:bg-gray-300">{t('recipes.cancel')}</button>
            {cookError && <p className="w-full text-sm text-red-600">{cookError}</p>}
          </form>
        )}

        {askForRating && (
          <div className="bg-amber-50 rounded-lg p-3 flex flex-wrap items-center gap-3 mb-3">
            <span className="text-sm">{t('recipes.howWasIt')}</span>
            <StarRating value={recipe.my_rating} onChange={rateFromPrompt} />
            <button onClick={() => setAskForRating(false)} className="text-sm text-gray-500 hover:text-gray-800">{t('recipes.skip')}</button>
          </div>
        )}

        {showHistory && history.length > 0 && (
          <div className="fade-in space-y-1 mb-2">
            {historyGroups.map((group) => (
              <div key={group.key} className="rounded-lg bg-gray-50">
                <button
                  type="button"
                  onClick={() => toggleGroup(group.key)}
                  aria-expanded={openGroups.has(group.key)}
                  className="w-full flex items-center gap-1.5 px-2 py-1.5 text-sm font-medium text-gray-700"
                >
                  <ExpandCaret className={`text-gray-400 transition-transform ${openGroups.has(group.key) ? 'rotate-90' : ''}`} />
                  {t(`recipes.historyGroup.${group.key}`)}
                  <span className="ml-auto text-gray-500 font-normal tabular-nums">{t('recipes.timesCookedShort', { count: group.items.length })}</span>
                </button>
                {openGroups.has(group.key) && (
                  <ul className="fade-in text-sm text-gray-700 space-y-1 max-h-48 overflow-y-auto px-2 pb-2 pl-7">
                    {group.items.map((event) => (
                      <li key={event.id} className="flex items-center gap-2">
                        <span className="tabular-nums">{formatDate(event.date_cooked)}</span>
                        <span className="text-gray-500">· {t('recipes.servings', { count: event.servings_made })}</span>
                        {event.logged_by_username && <span className="text-gray-400">· {event.logged_by_username}</span>}
                        <button onClick={() => onDeleteMeal(event.id)} className="icon-btn ml-auto hover:text-red-600" aria-label={t('recipes.removeLogEntry')}><CloseGlyph /></button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      <p className="text-xs text-gray-400">
        {t('recipes.addedMeta', {
          date: formatDate(recipe.created_at.slice(0, 10)),
          by: recipe.created_by_username || t('recipes.addedMetaUnknown'),
        })}
        {' · '}{t(`recipes.${SOURCE_TYPE_KEYS[recipe.source_type] || SOURCE_TYPE_KEYS.manual}`)}
      </p>

      <div className="flex gap-3 pt-2 border-t print:hidden">
        <button onClick={onEdit} className="btn btn-md btn-primary text-white hover:btn-primary">{t('recipes.edit')}</button>
        {recipe.ingredients.length > 0 && (
          <button onClick={() => onAddToShopping(servings)} className="btn btn-md btn-secondary text-gray-700 hover:bg-gray-300">
            {t('recipes.addToShopping')}
          </button>
        )}
        <button onClick={onDelete} className="btn btn-md btn-secondary text-red-600 hover:bg-gray-300">{t('recipes.delete')}</button>
      </div>
    </div>
  );
}
