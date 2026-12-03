// Deep link into the ingredient catalogue (Rezepte & Einkaufslisten config):
// opens the "Zutaten" section searched for this name, with the row marked.
// The name travels along so the page doesn't need an extra lookup.
export function ingredientCatalogUrl(id, name) {
  return `/recipe-shopping-config?ingredient=${id}&name=${encodeURIComponent(name)}`;
}
