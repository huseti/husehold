// Splits a dated history (newest first) into three non-overlapping periods --
// last month / older than a month / older than a year -- for the collapsible
// history views (cooking log in RecipeDetail, purchases in PurchaseHistory).
// `getDate` returns an item's ISO date (YYYY-MM-DD). Empty periods are left
// out; keys match the recipes.historyGroup.* translations.
export function groupByPeriod(items, getDate) {
  const today = new Date();
  const iso = (d) => d.toLocaleDateString('sv-SE');
  const monthAgo = new Date(today); monthAgo.setMonth(monthAgo.getMonth() - 1);
  const yearAgo = new Date(today); yearAgo.setFullYear(yearAgo.getFullYear() - 1);
  const month = iso(monthAgo);
  const year = iso(yearAgo);
  const groups = [
    { key: 'lastMonth', items: items.filter((i) => getDate(i) > month) },
    { key: 'olderThanMonth', items: items.filter((i) => getDate(i) <= month && getDate(i) > year) },
    { key: 'olderThanYear', items: items.filter((i) => getDate(i) <= year) },
  ];
  return groups.filter((g) => g.items.length > 0);
}
