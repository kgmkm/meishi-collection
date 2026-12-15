migrate((app) => {
  const persons = app.findCollectionByNameOrId("persons");
  persons.fields.add(new TextField({ name: "title", required: false, max: 200 }));
  persons.fields.add(new TextField({ name: "organization", required: false, max: 200 }));
  app.save(persons);
}, (app) => {
  const persons = app.findCollectionByNameOrId("persons");
  persons.fields.removeByName("title");
  persons.fields.removeByName("organization");
  app.save(persons);
});
