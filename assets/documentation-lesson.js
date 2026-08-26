(function () {
  "use strict";

  const pipelineDetails = {
    source: "Durable, reviewable source: Markdown or reStructuredText plus diagrams and links.",
    config: "The builder configuration defines navigation, extensions, theme, and output rules.",
    build: "MkDocs or Sphinx validates the source and generates a static HTML website.",
    output: "Generated HTML is disposable output. Rebuild it; do not hand-edit it as the authority.",
    host: "A web server or GitHub Pages serves the generated static files to a browser."
  };

  document.querySelectorAll("[data-pipeline]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-pipeline]").forEach((item) => item.classList.remove("active"));
      button.classList.add("active");
      document.getElementById("pipeline-detail").textContent = pipelineDetails[button.dataset.pipeline];
    });
  });

  document.querySelectorAll("[data-source-tab]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll("[data-source-tab]").forEach((item) => {
        item.classList.remove("active");
        item.setAttribute("aria-selected", "false");
        item.tabIndex = -1;
      });
      button.classList.add("active");
      button.setAttribute("aria-selected", "true");
      button.tabIndex = 0;
      document.querySelectorAll("[data-source-panel]").forEach((panel) => {
        panel.hidden = panel.dataset.sourcePanel !== button.dataset.sourceTab;
      });
    });
    button.addEventListener("keydown", (event) => {
      if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      event.preventDefault();
      const tabs = [...document.querySelectorAll("[data-source-tab]")];
      const direction = event.key === 'ArrowRight' ? 1 : -1;
      const next = tabs[(tabs.indexOf(button) + direction + tabs.length) % tabs.length];
      next.click();
      next.focus();
    });
  });

  const sortOrder = ["source", "builder", "output"];
  document.querySelectorAll("[data-sort]").forEach((button) => {
    button.dataset.choice = "source";
    button.addEventListener("click", () => {
      const next = (sortOrder.indexOf(button.dataset.choice) + 1) % sortOrder.length;
      button.dataset.choice = sortOrder[next];
      button.querySelector("span").textContent = `Your choice: ${sortOrder[next]}`;
      button.classList.remove("correct", "incorrect");
    });
  });
  const checkSort = document.getElementById("check-sort");
  if (checkSort) checkSort.addEventListener("click", () => {
    let correct = 0;
    document.querySelectorAll("[data-sort]").forEach((button) => {
      const isCorrect = button.dataset.choice === button.dataset.sort;
      button.classList.toggle("correct", isCorrect);
      button.classList.toggle("incorrect", !isCorrect);
      if (isCorrect) correct += 1;
      button.querySelector("span").textContent = isCorrect
        ? `Correct: ${button.dataset.sort}`
        : `Review: this is ${button.dataset.sort}`;
    });
    document.getElementById("sort-feedback").textContent = `${correct} of 6 correct. Source is edited; builders transform; output is regenerated.`;
  });

  document.querySelectorAll(".question").forEach((question) => {
    const feedback = question.querySelector(".feedback");
    question.querySelectorAll(".answer").forEach((answer) => {
      answer.addEventListener("click", () => {
        question.querySelectorAll(".answer").forEach((item) => item.classList.remove("correct", "incorrect"));
        const correct = answer.dataset.correct === "true";
        answer.classList.add(correct ? "correct" : "incorrect");
        feedback.textContent = correct ? answer.dataset.explain : `Not yet. ${question.dataset.hint}`;
      });
    });
  });
})();
