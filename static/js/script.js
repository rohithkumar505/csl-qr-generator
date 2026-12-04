// CSL QR Generator - frontend JavaScript.
// QR-type field switching + live preview via the Flask API, mobile
// sidebar, type pills, colour hex sync, copy-to-clipboard and
// confirm dialogs. No inline JS anywhere (keeps the CSP strict).

document.addEventListener("DOMContentLoaded", () => {
  // Mobile sidebar
  const sidebar = document.getElementById("sidebar");
  const toggle = document.getElementById("sidebar-toggle");
  const overlay = document.getElementById("sidebar-overlay");
  if (sidebar && toggle && overlay) {
    const closeSidebar = () => {
      sidebar.classList.remove("open");
      overlay.classList.remove("visible");
    };
    toggle.addEventListener("click", () => {
      sidebar.classList.toggle("open");
      overlay.classList.toggle("visible");
    });
    overlay.addEventListener("click", closeSidebar);
    sidebar.querySelectorAll("a").forEach((link) => link.addEventListener("click", closeSidebar));
  }

  // Confirm dialogs without inline JavaScript (keeps the CSP strict).
  document.querySelectorAll("form[data-confirm]").forEach((confirmForm) => {
    confirmForm.addEventListener("submit", (event) => {
      if (!window.confirm(confirmForm.dataset.confirm)) {
        event.preventDefault();
      }
    });
  });

  // Copy-to-clipboard buttons (e.g. dynamic QR permanent links).
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const original = button.textContent;
      try {
        await navigator.clipboard.writeText(button.dataset.copy);
        button.textContent = "Copied!";
      } catch (error) {
        button.textContent = "Copy failed";
      }
      window.setTimeout(() => { button.textContent = original; }, 1600);
    });
  });

  // Colour picker <-> hex text sync (inputs with data-color-for="<id>").
  document.querySelectorAll("[data-color-for]").forEach((hexInput) => {
    const picker = document.getElementById(hexInput.dataset.colorFor);
    if (!picker) return;
    picker.addEventListener("input", () => {
      hexInput.value = picker.value.toUpperCase();
    });
    hexInput.addEventListener("change", () => {
      const value = hexInput.value.trim();
      if (/^#[0-9a-fA-F]{6}$/.test(value)) {
        picker.value = value;
        hexInput.value = value.toUpperCase();
      } else {
        hexInput.value = picker.value.toUpperCase();
      }
    });
  });

  const typeSelect = document.getElementById("qr_type");
  const form = document.getElementById("qr-form");

  if (typeSelect) {
    const pills = document.querySelectorAll("[data-type-value]");
    const showFieldsFor = (type) => {
      document.querySelectorAll("[data-qr-fields]").forEach((group) => {
        group.hidden = group.dataset.qrFields !== type;
      });
      pills.forEach((pill) => pill.classList.toggle("active", pill.dataset.typeValue === type));
    };
    showFieldsFor(typeSelect.value);
    typeSelect.addEventListener("change", () => showFieldsFor(typeSelect.value));
    pills.forEach((pill) => {
      pill.addEventListener("click", () => {
        typeSelect.value = pill.dataset.typeValue;
        typeSelect.dispatchEvent(new Event("change"));
      });
    });
  }

  const saveButton = document.getElementById("qr-save");
  if (saveButton && form) {
    saveButton.addEventListener("click", async () => {
      const status = document.getElementById("qr-save-status");
      const errorBox = document.getElementById("qr-error");
      saveButton.disabled = true;
      const original = saveButton.textContent;
      saveButton.textContent = "Saving...";
      status.hidden = false;
      status.textContent = "Saving to the cloud (Firestore)...";

      try {
        const response = await fetch("/api/qr/save", {
          method: "POST",
          body: new FormData(form),
        });
        const contentType = response.headers.get("content-type") || "";
        if (!contentType.includes("application/json")) {
          throw new Error("Please log in before saving a QR code.");
        }
        const data = await response.json();
        if (!response.ok) {
          throw new Error(data.message || "Could not save that QR code.");
        }
        errorBox.hidden = true;
        status.innerHTML = "";
        const link = document.createElement("a");
        link.href = data.history_url;
        link.textContent = "Saved! View it in My QR Codes";
        status.appendChild(link);
        saveButton.textContent = "Saved ✓";
      } catch (error) {
        status.hidden = true;
        errorBox.textContent = error.message;
        errorBox.hidden = false;
        saveButton.textContent = original;
      } finally {
        saveButton.disabled = false;
      }
    });
  }

  if (form) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();

      const errorBox = document.getElementById("qr-error");
      const preview = document.getElementById("qr-preview");
      const generateButton = document.getElementById("qr-generate-btn");
      errorBox.hidden = true;
      if (generateButton) {
        generateButton.disabled = true;
        generateButton.textContent = "Generating...";
      }

      try {
        const response = await fetch("/api/qr/preview", {
          method: "POST",
          body: new FormData(form),
        });
        const data = await response.json();

        if (!response.ok) {
          throw new Error(data.message || "Could not generate that QR code.");
        }

        document.getElementById("qr-preview-image").src = data.data_url;
        document.getElementById("qr-payload").textContent = data.payload;
        const download = document.getElementById("qr-download");
        download.href = data.data_url;
        const placeholder = document.getElementById("qr-placeholder");
        if (placeholder) placeholder.hidden = true;
        preview.hidden = false;
        preview.scrollIntoView({ behavior: "smooth", block: "center" });
      } catch (error) {
        preview.hidden = true;
        const placeholder = document.getElementById("qr-placeholder");
        if (placeholder) placeholder.hidden = false;
        errorBox.textContent = error.message;
        errorBox.hidden = false;
      } finally {
        if (generateButton) {
          generateButton.disabled = false;
          generateButton.textContent = "Generate Preview";
        }
      }
    });
  }
});
