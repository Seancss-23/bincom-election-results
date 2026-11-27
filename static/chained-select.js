// Chained selects: when a select with data-next changes, load the options of
// the select it points to from a JSON endpoint (LGA -> ward -> polling unit).
(function () {
  "use strict";

  var latestRequest = {}; // select id -> number of the newest request, to ignore stale replies

  function byId(id) {
    return id ? document.getElementById(id) : null;
  }

  function statusFor(select) {
    return byId(select.id + "-status");
  }

  function showStatus(select, message, isError, retry) {
    var status = statusFor(select);
    if (!status) { return; }
    status.textContent = message;
    status.className = "select-status" + (isError ? " is-error" : "");
    if (retry) {
      var button = document.createElement("button");
      button.type = "button";
      button.textContent = "Try again";
      button.addEventListener("click", retry);
      status.appendChild(document.createTextNode(" "));
      status.appendChild(button);
    }
  }

  function fillSelect(select, placeholder, items, enabled) {
    select.innerHTML = "";
    var first = document.createElement("option");
    first.value = "";
    first.textContent = placeholder;
    select.appendChild(first);
    items.forEach(function (item) {
      var option = document.createElement("option");
      option.value = item.id;
      option.textContent = item.label;
      select.appendChild(option);
    });
    select.disabled = !enabled;
  }

  // Put every select after `select` back to its "choose the previous one first" state.
  function resetAfter(select) {
    var next = byId(select.dataset.next);
    while (next) {
      latestRequest[next.id] = (latestRequest[next.id] || 0) + 1;
      fillSelect(next, next.dataset.waiting, [], false);
      showStatus(next, "", false);
      next = byId(next.dataset.next);
    }
  }

  function loadChildOf(parent) {
    var child = byId(parent.dataset.next);
    var requestNumber = (latestRequest[child.id] || 0) + 1;
    latestRequest[child.id] = requestNumber;

    fillSelect(child, "Loading…", [], false);
    showStatus(child, "Loading…", false);

    var url = parent.dataset.url + "?" + parent.dataset.param + "=" + encodeURIComponent(parent.value);
    fetch(url, { headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) { throw new Error("Server replied " + response.status); }
        return response.json();
      })
      .then(function (items) {
        if (latestRequest[child.id] !== requestNumber) { return; }
        if (items.length === 0) {
          fillSelect(child, child.dataset.empty, [], false);
          showStatus(child, child.dataset.empty + ".", false);
          return;
        }
        fillSelect(child, child.dataset.placeholder, items, true);
        showStatus(child, "", false);
        updateSubmit(child.form);
      })
      .catch(function () {
        if (latestRequest[child.id] !== requestNumber) { return; }
        fillSelect(child, child.dataset.waiting, [], false);
        showStatus(child, "We couldn't load this list. Check your connection.", true, function () {
          loadChildOf(parent);
        });
      });
  }

  // Forms marked data-disable-until-valid keep their button off until every choice is made.
  function updateSubmit(form) {
    if (!form || !("disableUntilValid" in form.dataset)) { return; }
    var button = form.querySelector("button[type=submit]");
    if (button) { button.disabled = !form.checkValidity(); }
  }

  document.querySelectorAll("select[data-next]").forEach(function (select) {
    select.addEventListener("change", function () {
      resetAfter(select);
      if (select.value) { loadChildOf(select); }
      updateSubmit(select.form);
    });
  });

  document.querySelectorAll("form[data-disable-until-valid]").forEach(function (form) {
    form.addEventListener("change", function () { updateSubmit(form); });
    updateSubmit(form);
  });

  // Forms marked data-single-submit lock their button once sent, so a double click saves once.
  document.querySelectorAll("form[data-single-submit]").forEach(function (form) {
    var button = form.querySelector("button[type=submit]");
    var label = button.textContent;
    form.addEventListener("submit", function () {
      button.disabled = true;
      button.textContent = "Saving…";
    });
    // Returning with the browser's back button must not leave the button stuck.
    window.addEventListener("pageshow", function (event) {
      if (event.persisted) {
        button.disabled = false;
        button.textContent = label;
      }
    });
  });
}());
