migrate((app) => {
  const jobs = app.findCollectionByNameOrId("intake_jobs");
  jobs.fields.add(new TextField({ name: "retake_card", required: false, max: 100 }));
  app.save(jobs);
}, (app) => {
  const jobs = app.findCollectionByNameOrId("intake_jobs");
  jobs.fields.removeByName("retake_card");
  app.save(jobs);
});
