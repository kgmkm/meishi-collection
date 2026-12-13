migrate((app) => {
  const cards = app.findCollectionByNameOrId("cards");
  cards.fields.add(new FileField({ name: "overlay_front", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp"] }));
  cards.fields.add(new FileField({ name: "overlay_back", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp"] }));
  cards.fields.add(new JSONField({ name: "corners", required: false }));
  app.save(cards);
}, (app) => {
  const cards = app.findCollectionByNameOrId("cards");
  cards.fields.removeByName("overlay_front");
  cards.fields.removeByName("overlay_back");
  cards.fields.removeByName("corners");
  app.save(cards);
});
