(function () {
  "use strict";

  if (window.LibraryValidation) return;

  function fieldLabel(input) {
    const label = input.closest("label") || (input.id && document.querySelector(`label[for="${input.id}"]`));
    return label ? label.textContent.replace(/\s+/g, " ").trim() : input.name || "This field";
  }

  function errorMessage(input) {
    if (input.validity.valueMissing) return `${fieldLabel(input)} is required.`;
    if (input.validity.typeMismatch) return `Enter a valid ${input.type === "email" ? "email address" : "value"}.`;
    if (input.validity.rangeUnderflow) return `Enter a value of at least ${input.min}.`;
    if (input.validity.rangeOverflow) return `Enter a value no greater than ${input.max}.`;
    if (input.validity.tooShort) return `Enter at least ${input.minLength} characters.`;
    if (input.validity.tooLong) return `Use no more than ${input.maxLength} characters.`;
    if (input.validity.patternMismatch) return input.dataset.validationMessage || "Use the requested format.";
    return input.dataset.validationMessage || "Check this value and try again.";
  }

  function errorElement(input) {
    let id = input.id || input.name;
    if (!id) {
      id = `field-${Math.random().toString(36).slice(2)}`;
      input.id = id;
    }
    let error = document.getElementById(`${id}-error`);
    if (!error) {
      error = document.createElement("span");
      error.id = `${id}-error`;
      error.className = "field-error";
      error.setAttribute("role", "alert");
      const target = input.closest(".input-group") || input;
      target.insertAdjacentElement("afterend", error);
    }
    return error;
  }

  function clear(input) {
    input.removeAttribute("aria-invalid");
    input.classList.remove("field-invalid");
    const error = document.getElementById(`${input.id || input.name}-error`);
    if (error) error.textContent = "";
  }

  function show(input, message) {
    const error = errorElement(input);
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", error.id);
    input.classList.add("field-invalid");
    error.textContent = message;
  }

  function summary(form, message) {
    let element = form.querySelector("[data-validation-summary]");
    if (!element) {
      element = document.createElement("div");
      element.className = "validation-summary";
      element.dataset.validationSummary = "";
      element.setAttribute("role", "alert");
      form.prepend(element);
    }
    element.textContent = message;
  }

  function validate(input) {
    if (input.validity.valid) {
      clear(input);
      return true;
    }
    show(input, errorMessage(input));
    return false;
  }

  window.LibraryValidation = { clear, show, summary, validate };

  document.addEventListener("invalid", (event) => {
    if (event.target instanceof HTMLInputElement || event.target instanceof HTMLSelectElement || event.target instanceof HTMLTextAreaElement) {
      show(event.target, errorMessage(event.target));
    }
  }, true);

  document.addEventListener("input", (event) => {
    if (event.target.matches("input, select, textarea") && event.target.validity.valid) clear(event.target);
  });
})();
