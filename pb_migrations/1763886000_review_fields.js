migrate((app) => {
  const persons = app.findCollectionByNameOrId("persons");
  persons.fields.add(new TextField({ name: "reading", required: false, max: 200 }));
  app.save(persons);

  const cards = app.findCollectionByNameOrId("cards");
  cards.fields.add(new SelectField({ name: "review_status", required: false, maxSelect: 1, values: ["draft", "confirmed"] }));
  cards.fields.add(new JSONField({ name: "review_flags", required: false }));
  app.save(cards);
}, (app) => {
  const persons = app.findCollectionByNameOrId("persons");
  persons.fields.removeByName("reading");
  app.save(persons);

  const cards = app.findCollectionByNameOrId("cards");
  cards.fields.removeByName("review_status");
  cards.fields.removeByName("review_flags");
  app.save(cards);
});
