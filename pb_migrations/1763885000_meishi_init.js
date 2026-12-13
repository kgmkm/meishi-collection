migrate((app) => {
  const authRule = "@request.auth.id != ''";

  // note: the default "users" auth collection already exists and is used as-is.

  // ---- persons ----
  const persons = new Collection({
    name: "persons",
    type: "base",
    listRule: authRule,
    viewRule: authRule,
    createRule: authRule,
    updateRule: authRule,
    deleteRule: authRule,
    fields: [
      { name: "handle", type: "text", required: true, max: 200 },
      { name: "real_name", type: "text", required: false, max: 200 },
      { name: "circle", type: "text", required: false, max: 200 },
      { name: "tags", type: "json", required: false },
      { name: "memo", type: "editor", required: false }
    ]
  });
  app.save(persons);
  const personsId = app.findCollectionByNameOrId("persons").id;

  // ---- cards ----
  const cards = new Collection({
    name: "cards",
    type: "base",
    listRule: authRule,
    viewRule: authRule,
    createRule: authRule,
    updateRule: authRule,
    deleteRule: authRule,
    fields: [
      { name: "person", type: "relation", required: true, collectionId: personsId, maxSelect: 1, cascadeDelete: true },
      { name: "image_front", type: "file", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp"] },
      { name: "image_back", type: "file", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp"] },
      { name: "photo_front", type: "file", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp", "image/heic"] },
      { name: "photo_back", type: "file", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp", "image/heic"] },
      { name: "event_name", type: "text", required: false, max: 200 },
      { name: "event_date", type: "date", required: false },
      { name: "place", type: "text", required: false, max: 200 },
      { name: "memo", type: "editor", required: false },
      { name: "qr_url", type: "url", required: false },
      { name: "ocr_raw", type: "json", required: false }
    ]
  });
  app.save(cards);

  // ---- sns_links ----
  const snsLinks = new Collection({
    name: "sns_links",
    type: "base",
    listRule: authRule,
    viewRule: authRule,
    createRule: authRule,
    updateRule: authRule,
    deleteRule: authRule,
    fields: [
      { name: "person", type: "relation", required: true, collectionId: personsId, maxSelect: 1, cascadeDelete: true },
      { name: "service", type: "text", required: true, max: 100 },
      { name: "account_id", type: "text", required: false, max: 300 },
      { name: "url", type: "url", required: false }
    ]
  });
  app.save(snsLinks);
}, (app) => {
  for (const name of ["sns_links", "cards", "persons"]) {
    try {
      const c = app.findCollectionByNameOrId(name);
      app.delete(c);
    } catch (_) {}
  }
});
