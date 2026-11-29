import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { purchaseService, fetchAllPages } from '../services/api';
import { unitLabel } from '../utils/localized';
import { groupByPeriod } from '../utils/historyPeriods';
import { ExpandCaret } from './icons/uiIcons';

const PERIODS = [
  { key: 'month', days: 30 },
  { key: 'year', days: 365 },
  { key: 'all', days: null },
];

function startDate(days) {
  if (!days) return undefined;
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toLocaleDateString('sv-SE');
}

// Read-only shopping history: what we buy most, and what was bought when.
// Records are written by ticking items off on the list (see PurchaseRecord).
export default function PurchaseHistory({ units, listId, listName, onReAdd }) {
  const { t, i18n } = useTranslation();
  const [period, setPeriod] = useState('month');
  const [search, setSearch] = useState('');
  const [top, setTop] = useState([]);
  const [recent, setRecent] = useState([]);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState('');
  // Which period groups of "recent purchases" are unfolded; null = the
  // default (newest group open, or all of them while searching so no hit
  // stays hidden). Reset whenever the filters change.
  const [openGroups, setOpenGroups] = useState(null);

  useEffect(() => {
    const timer = setTimeout(async () => {
      const params = {
        list: listId,
        start: startDate(PERIODS.find((p) => p.key === period).days),
        q: search.trim() || undefined,
      };
      try {
        // All pages: a busy list passes the API's 100-per-page well within a
        // year, and the older period groups would silently come up short.
        const [summaryRes, records] = await Promise.all([
          purchaseService.summary({ ...params, limit: 15 }),
          fetchAllPages(purchaseService, params),
        ]);
        setTop(summaryRes.data);
        setRecent(records);
        setOpenGroups(null);
      } catch (error) {
        console.error('Error loading purchase history:', error);
      } finally {
        setLoading(false);
      }
    }, search ? 250 : 0);
    return () => clearTimeout(timer);
  }, [period, search, listId]);

  const formatDate = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString(i18n.language);
  const quantityText = (quantity, unitId) => {
    if (quantity === null) return '';
    return `${Number(quantity)} ${unitLabel(units.find((u) => u.id === unitId), i18n.language)}`.trim();
  };

  const handleReAdd = async (entry) => {
    try {
      await onReAdd(entry);
      setNotice(t('shoppingList.reAdded', { title: entry.title, list: listName }));
    } catch (error) {
      console.error('Error re-adding item:', error);
    }
  };

  // Same periods as the cooking history (last month / older / older than a
  // year), each split into days -- newest first, already sorted server-side.
  const byDay = (records) => records.reduce((days, record) => {
    const last = days[days.length - 1];
    if (last && last.date === record.purchased_on) last.records.push(record);
    else days.push({ date: record.purchased_on, records: [record] });
    return days;
  }, []);
  const periodGroups = groupByPeriod(recent, (r) => r.purchased_on);
  const openKeys = openGroups
    ?? new Set(search.trim() ? periodGroups.map((g) => g.key) : periodGroups.slice(0, 1).map((g) => g.key));
  const toggleGroup = (key) => {
    const next = new Set(openKeys);
    if (next.has(key)) next.delete(key); else next.add(key);
    setOpenGroups(next);
  };

  return (
    <div>
      <div className="flex flex-wrap gap-3 mb-6">
        <input
          type="search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={t('shoppingList.historySearch')}
          className="flex-1 min-w-48 px-4 py-2 border border-gray-300 rounded-lg"
        />
        <select value={period} onChange={(e) => setPeriod(e.target.value)} className="px-3 py-2 border border-gray-300 rounded-lg">
          {PERIODS.map((p) => <option key={p.key} value={p.key}>{t(`shoppingList.period.${p.key}`)}</option>)}
        </select>
      </div>

      <p className="text-sm text-gray-500 mb-4">{t('shoppingList.historyFor', { list: listName })}</p>

      {notice && <p className="text-sm text-green-600 mb-4">{notice}</p>}
      {loading && <p className="text-gray-500">{t('common.loading')}</p>}

      {!loading && recent.length === 0 && <p className="text-gray-500">{t('shoppingList.historyEmpty')}</p>}

      {top.length > 0 && (
        <section className="mb-8">
          <h3 className="text-xl font-semibold mb-3">{t('shoppingList.historyTop')}</h3>
          <div className="bg-white rounded-xl shadow divide-y">
            {top.map((entry) => (
              <div key={entry.title.toLowerCase()} className="p-3 flex flex-wrap items-center gap-x-4 gap-y-1">
                <span className="flex-1 min-w-32 font-medium">{entry.title}</span>
                <span className="text-sm text-gray-600">{t('shoppingList.boughtTimes', { count: entry.count })}</span>
                <span className="text-sm text-gray-400">{t('shoppingList.lastBought', { date: formatDate(entry.last_purchased) })}</span>
                <button onClick={() => handleReAdd(entry)} className="text-sm text-eucalyptus-600 hover:underline">
                  + {t('shoppingList.reAdd')}
                </button>
              </div>
            ))}
          </div>
        </section>
      )}

      {periodGroups.length > 0 && (
        <section>
          <h3 className="text-xl font-semibold mb-3">{t('shoppingList.historyRecent')}</h3>
          <div className="space-y-3">
            {periodGroups.map((group) => (
              <div key={group.key}>
                <button
                  type="button"
                  onClick={() => toggleGroup(group.key)}
                  aria-expanded={openKeys.has(group.key)}
                  className="w-full flex items-center gap-1.5 py-1.5 font-medium text-gray-700"
                >
                  <ExpandCaret className={`text-gray-400 transition-transform ${openKeys.has(group.key) ? 'rotate-90' : ''}`} />
                  {t(`recipes.historyGroup.${group.key}`)}
                  <span className="ml-auto text-sm text-gray-500 font-normal tabular-nums">
                    {t('shoppingList.historyItemCount', { count: group.items.length })}
                  </span>
                </button>
                {openKeys.has(group.key) && (
                  <div className="fade-in space-y-4 mt-1">
                    {byDay(group.items).map((day) => (
                      <div key={day.date} className="bg-white rounded-xl shadow">
                        <p className="px-4 py-2 text-sm font-medium text-gray-500 border-b">{formatDate(day.date)}</p>
                        <ul className="divide-y">
                          {day.records.map((record) => (
                            <li key={record.id} className="px-4 py-2 flex flex-wrap items-center gap-x-3">
                              <span className="flex-1 min-w-32">
                                {record.quantity !== null && <span className="font-medium">{quantityText(record.quantity, record.unit)} </span>}
                                {record.title}
                              </span>
                              <span className="text-xs text-gray-400">
                                {record.purchased_by_username}
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
