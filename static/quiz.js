(() => {
  const root = document.getElementById("quiz-app");
  if (!root) return;

  const questions = JSON.parse(root.dataset.questions);
  const answers = JSON.parse(root.dataset.answers || "{}");
  const attemptId = root.dataset.attemptId;
  const mode = root.dataset.mode;
  const deadline = root.dataset.deadline ? Date.parse(root.dataset.deadline) : null;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const number = document.getElementById("question-number");
  const domain = document.getElementById("question-domain");
  const questionText = document.getElementById("question-text");
  const hint = document.getElementById("answer-hint");
  const choices = document.getElementById("choices");
  const grid = document.getElementById("question-grid");
  const answeredCount = document.getElementById("answered-count");
  const status = document.getElementById("save-status");
  const error = document.getElementById("quiz-error");
  const timer = document.getElementById("timer");
  const checkButton = document.getElementById("check-answer");
  const feedbackBox = document.getElementById("answer-feedback");
  const feedbackByQuestion = {};
  let current = 0;
  let saveTimeout = null;
  let saveQueue = Promise.resolve();
  let submitting = false;
  let checking = false;

  function selectedFor(index) {
    return Array.isArray(answers[String(index)]) ? answers[String(index)] : [];
  }

  function renderGrid() {
    grid.replaceChildren();
    questions.forEach((question, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = String(index + 1);
      button.classList.toggle("answered", selectedFor(index).length > 0);
      button.classList.toggle("checked", Boolean(feedbackByQuestion[String(index)]));
      button.classList.toggle("current", index === current);
      button.disabled = checking;
      button.setAttribute("aria-label", `Câu ${index + 1}`);
      button.addEventListener("click", () => {
        current = index;
        renderQuestion();
      });
      grid.append(button);
    });

    const done = questions.reduce(
      (count, question, index) => count + Number(selectedFor(index).length > 0),
      0
    );
    answeredCount.textContent = `${done}/${questions.length} câu đã trả lời`;
    document.getElementById("progress-value").style.width =
      `${Math.round((done / questions.length) * 100)}%`;
  }

  function scheduleSave() {
    status.textContent = "Đang lưu…";
    clearTimeout(saveTimeout);
    saveTimeout = setTimeout(() => {
      saveQueue = saveQueue.then(saveAnswers).catch((saveError) => {
        status.textContent = "Chưa lưu được";
        error.textContent = saveError.message;
      });
    }, 350);
  }

  async function saveAnswers() {
    const response = await fetch(`/attempts/${attemptId}/save`, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
      },
      body: JSON.stringify({ answers }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Không thể lưu câu trả lời.");
    status.textContent = "Đã lưu câu trả lời";
    error.textContent = "";
  }

  function renderQuestion() {
    const question = questions[current];
    const feedback = feedbackByQuestion[String(current)];
    number.textContent = `Câu ${current + 1} / ${questions.length}`;
    domain.textContent = question.domain;
    questionText.textContent = question.question;
    hint.textContent = mode === "full"
      ? `Chọn ${question.answer_count} đáp án rồi bấm “Kiểm tra đáp án”.`
      : question.answer_count > 1
        ? `Chọn ${question.answer_count} đáp án. Kết quả chỉ hiện sau khi nộp bài.`
        : "Chọn một đáp án. Kết quả chỉ hiện sau khi nộp bài.";

    const legend = document.createElement("legend");
    legend.className = "sr-only";
    legend.textContent = "Các lựa chọn trả lời";
    choices.replaceChildren(legend);

    question.choices.forEach((text, choiceIndex) => {
      const label = document.createElement("label");
      label.className = "choice";
      const input = document.createElement("input");
      input.type = question.answer_count > 1 ? "checkbox" : "radio";
      input.name = `question-${current}`;
      input.value = String(choiceIndex);
      input.checked = selectedFor(current).includes(choiceIndex);
      input.disabled = checking;
      input.addEventListener("change", () => {
        if (input.type === "radio") {
          answers[String(current)] = [choiceIndex];
        } else {
          const selected = new Set(selectedFor(current));
          if (
            input.checked &&
            !selected.has(choiceIndex) &&
            selected.size >= question.answer_count
          ) {
            input.checked = false;
            error.textContent = `Chỉ chọn tối đa ${question.answer_count} đáp án.`;
            return;
          }
          if (input.checked) selected.add(choiceIndex);
          else selected.delete(choiceIndex);
          answers[String(current)] = Array.from(selected).sort((a, b) => a - b);
        }
        delete feedbackByQuestion[String(current)];
        error.textContent = "";
        renderQuestion();
        scheduleSave();
      });
      const textNode = document.createElement("span");
      textNode.textContent = text;
      const isCorrectChoice = feedback?.correct_choices.includes(choiceIndex);
      label.classList.toggle("correct", Boolean(isCorrectChoice));
      label.classList.toggle(
        "incorrect",
        Boolean(feedback && input.checked && !isCorrectChoice)
      );
      label.append(input, textNode);
      choices.append(label);
    });

    document.getElementById("previous").disabled = current === 0 || checking;
    document.getElementById("next").disabled =
      current === questions.length - 1 || checking;
    document.getElementById("finish").disabled = submitting || checking;
    if (checkButton) {
      checkButton.disabled =
        checking ||
        Boolean(feedback) ||
        selectedFor(current).length !== question.answer_count;
    }
    renderFeedback(feedback);
    renderGrid();
  }

  function renderFeedback(feedback) {
    feedbackBox.replaceChildren();
    feedbackBox.hidden = !feedback;
    if (!feedback) return;

    feedbackBox.className = `feedback-box ${feedback.is_correct ? "correct" : "incorrect"}`;
    const headline = document.createElement("strong");
    headline.textContent = feedback.is_correct ? "Chính xác!" : "Chưa chính xác.";
    const correctAnswer = document.createElement("p");
    correctAnswer.textContent =
      `Đáp án đúng: ${feedback.correct_choices.map((index) => questions[current].choices[index]).join("; ")}`;
    feedbackBox.append(headline, correctAnswer);
    if (feedback.explanation) {
      const explanation = document.createElement("p");
      explanation.textContent = feedback.explanation;
      feedbackBox.append(explanation);
    }
  }

  async function checkAnswer() {
    if (mode !== "full" || checking || submitting) return;
    const index = current;
    const question = questions[index];
    if (selectedFor(index).length !== question.answer_count) {
      error.textContent = `Hãy chọn đủ ${question.answer_count} đáp án trước khi kiểm tra.`;
      return;
    }

    checking = true;
    clearTimeout(saveTimeout);
    status.textContent = "Đang kiểm tra câu trả lời…";
    error.textContent = "";
    renderQuestion();
    try {
      await saveQueue;
      await saveAnswers();
      const response = await fetch(`/attempts/${attemptId}/check`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify({
          question_index: index,
          selected: selectedFor(index),
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Không thể kiểm tra đáp án.");
      feedbackByQuestion[String(index)] = result;
      status.textContent = "Đã kiểm tra câu trả lời";
    } catch (checkError) {
      status.textContent = "Chưa kiểm tra được";
      error.textContent = checkError.message;
    } finally {
      checking = false;
      renderQuestion();
    }
  }

  async function finish(automatic) {
    if (submitting) return;
    if (!automatic && !window.confirm("Nộp bài và xem kết quả?")) return;
    submitting = true;
    clearTimeout(saveTimeout);
    status.textContent = "Đang nộp bài…";
    document.getElementById("finish").disabled = true;

    try {
      await saveQueue;
      const response = await fetch(`/attempts/${attemptId}/submit`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify({ answers }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Không thể nộp bài.");
      window.location.assign(result.redirect);
    } catch (submitError) {
      submitting = false;
      document.getElementById("finish").disabled = false;
      status.textContent = "Chưa nộp được";
      error.textContent = submitError.message;
    }
  }

  document.getElementById("previous").addEventListener("click", () => {
    current -= 1;
    renderQuestion();
  });
  document.getElementById("next").addEventListener("click", () => {
    current += 1;
    renderQuestion();
  });
  document.getElementById("finish").addEventListener("click", () => finish(false));
  if (checkButton) checkButton.addEventListener("click", checkAnswer);

  if (deadline !== null) {
    const updateTimer = () => {
      const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      const minutes = String(Math.floor(remaining / 60)).padStart(2, "0");
      const seconds = String(remaining % 60).padStart(2, "0");
      timer.textContent = `${minutes}:${seconds}`;
      if (remaining === 0) finish(true);
    };
    updateTimer();
    window.setInterval(updateTimer, 1000);
  }

  renderQuestion();
})();
