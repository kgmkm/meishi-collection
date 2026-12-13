migrate((app) => {
  const authRule = "@request.auth.id != ''";
  const jobs = new Collection({
    name: "intake_jobs",
    type: "base",
    listRule: authRule,
    viewRule: authRule,
    createRule: authRule,
    updateRule: authRule,
    deleteRule: authRule,
    fields: [
      { name: "photo_front", type: "file", required: true, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp", "image/heic"] },
      { name: "photo_back", type: "file", required: false, maxSelect: 1, maxSize: 20971520, mimeTypes: ["image/jpeg", "image/png", "image/webp", "image/heic"] },
      { name: "event_name", type: "text", required: false, max: 200 },
      { name: "event_date", type: "date", required: false },
      { name: "place", type: "text", required: false, max: 200 },
      { name: "status", type: "select", required: true, maxSelect: 1, values: ["pending", "processing", "done", "error"] },
      { name: "error_msg", type: "text", required: false, max: 1000 },
      { name: "result_card", type: "text", required: false, max: 100 }
    ]
  });
  app.save(jobs);
}, (app) => {
  const jobs = app.findCollectionByNameOrId("intake_jobs");
  app.delete(jobs);
});
