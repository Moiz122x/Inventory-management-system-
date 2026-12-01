document.addEventListener("submit", (event) => {
  const message = event.target.dataset ? event.target.dataset.confirm : "";
  if (message && !window.confirm(message)) {
    event.preventDefault();
  }
});

const stockProduct = document.getElementById("stock-product");
const stockHint = document.getElementById("stock-hint");
const movementType = document.getElementById("movement-type");

if (stockProduct && stockHint && movementType) {
  const refreshHint = () => {
    const option = stockProduct.selectedOptions[0];
    const onHand = option && option.dataset.qty ? `On hand: ${option.dataset.qty}. ` : "";
    const extra = movementType.value === "adjustment"
      ? "Use a positive number to add stock and a negative number to remove it."
      : "Enter how many units to move.";
    stockHint.textContent = `${onHand}${extra}`;
  };
  stockProduct.addEventListener("change", refreshHint);
  movementType.addEventListener("change", refreshHint);
}

const txnForm = document.getElementById("txn-form");
if (txnForm) {
  const body = document.getElementById("line-body");
  const template = document.getElementById("line-template");
  const addLineButton = document.getElementById("add-line");
  const partySelect = document.getElementById("party-select");
  const partyNameInput = document.getElementById("party-name");
  const priceKey = txnForm.dataset.price === "cost" ? "cost" : "sell";
  const maxLines = 30;

  if (partySelect && partyNameInput) {
    const syncParty = () => {
      const selected = partySelect.selectedOptions[0];
      if (selected && selected.value) {
        partyNameInput.value = selected.dataset.name || selected.textContent.trim();
        partyNameInput.readOnly = true;
      } else {
        partyNameInput.readOnly = false;
      }
    };
    partySelect.addEventListener("change", () => {
      const selected = partySelect.selectedOptions[0];
      if (selected && !selected.value) {
        partyNameInput.value = "";
        partyNameInput.readOnly = false;
        partyNameInput.focus();
      } else {
        syncParty();
      }
    });
    syncParty();
  }

  const money = (value) => `$${value.toFixed(2)}`;

  const refreshAddButton = () => {
    if (addLineButton) {
      addLineButton.disabled = body.children.length >= maxLines;
    }
  };

  const recalc = () => {
    let total = 0;
    body.querySelectorAll(".line-row").forEach((row) => {
      const qty = Number(row.querySelector(".line-qty").value) || 0;
      const price = Number(row.querySelector(".line-price").value) || 0;
      const line = qty * price;
      total += line;
      row.querySelector(".line-total").textContent = money(line);
    });
    document.getElementById("grand-total").textContent = `Total ${money(total)}`;
    refreshAddButton();
  };

  const bind = (row) => {
    row.querySelector(".product-select").addEventListener("change", (event) => {
      const option = event.target.selectedOptions[0];
      if (option && option.dataset[priceKey] !== undefined && option.value) {
        row.querySelector(".line-price").value = Number(option.dataset[priceKey]).toFixed(2);
      }
      recalc();
    });
    row.querySelector(".line-qty").addEventListener("input", recalc);
    row.querySelector(".line-price").addEventListener("input", recalc);
    row.querySelector(".remove-line").addEventListener("click", () => {
      if (body.children.length === 1) {
        return;
      }
      row.remove();
      recalc();
    });
  };

  const appendRow = (initial = null) => {
    if (body.children.length >= maxLines) {
      return;
    }
    const row = template.content.firstElementChild.cloneNode(true);
    if (initial) {
      row.querySelector(".product-select").value = String(initial.product_id || "");
      row.querySelector(".line-qty").value = String(initial.quantity ?? "1");
      row.querySelector(".line-price").value = String(initial.unit_price ?? "0");
    }
    body.appendChild(row);
    bind(row);
  };

  addLineButton.addEventListener("click", () => {
    appendRow();
    recalc();
  });

  const initialScript = document.getElementById("initial-lines");
  let initialLines = [];
  if (initialScript) {
    try {
      initialLines = JSON.parse(initialScript.textContent) || [];
    } catch (_err) {
      initialLines = [];
    }
  }

  if (initialLines.length > 0) {
    initialLines.forEach((line) => appendRow(line));
  } else {
    appendRow();
  }
  recalc();
}

function drawActivityChart(canvas, series) {
  const ctx = canvas.getContext("2d");
  if (!ctx || !Array.isArray(series) || series.length === 0) {
    return;
  }

  const css = getComputedStyle(document.documentElement);
  const color = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
  const ink = color("--ink", "#1d1914");
  const muted = color("--muted", "#6e675d");
  const line = color("--line", "#e4dccf");
  const salesColor = color("--accent", "#c4622d");
  const purchaseColor = color("--good", "#2c6a4a");

  const density = window.devicePixelRatio || 1;
  const width = Math.max(canvas.parentElement ? canvas.parentElement.clientWidth : 600, 320);
  const height = 220;
  canvas.style.width = "100%";
  canvas.style.height = `${height}px`;
  canvas.width = Math.round(width * density);
  canvas.height = Math.round(height * density);
  ctx.setTransform(density, 0, 0, density, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const pad = { top: 18, right: 14, bottom: 38, left: 52 };
  const plotWidth = width - pad.left - pad.right;
  const plotHeight = height - pad.top - pad.bottom;
  let peak = 0;
  series.forEach((row) => {
    peak = Math.max(peak, Number(row.sales) || 0, Number(row.purchases) || 0);
  });
  const ceiling = Math.max(50, Math.ceil(peak / 50) * 50);

  ctx.font = "12px system-ui, sans-serif";
  ctx.lineWidth = 1;
  for (let step = 0; step <= 4; step += 1) {
    const y = pad.top + plotHeight - (plotHeight * step) / 4;
    ctx.strokeStyle = line;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillStyle = muted;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(`$${Math.round((ceiling * step) / 4)}`, pad.left - 8, y);
  }

  const groupWidth = plotWidth / series.length;
  const barWidth = Math.max(6, Math.min(22, groupWidth / 3));
  series.forEach((row, index) => {
    const center = pad.left + groupWidth * (index + 0.5);
    const bars = [
      { value: Number(row.sales) || 0, color: salesColor, offset: -barWidth - 2 },
      { value: Number(row.purchases) || 0, color: purchaseColor, offset: 2 },
    ];
    bars.forEach((bar) => {
      const barHeight = (bar.value / ceiling) * plotHeight;
      ctx.fillStyle = bar.color;
      ctx.fillRect(center + bar.offset, pad.top + plotHeight - barHeight, barWidth, barHeight);
    });
    ctx.fillStyle = ink;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(row.day, center, pad.top + plotHeight + 10);
  });

  const legendY = pad.top / 2;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  ctx.fillStyle = salesColor;
  ctx.fillRect(width - 150, legendY - 5, 10, 10);
  ctx.fillStyle = muted;
  ctx.fillText("Sales", width - 135, legendY);
  ctx.fillStyle = purchaseColor;
  ctx.fillRect(width - 78, legendY - 5, 10, 10);
  ctx.fillStyle = muted;
  ctx.fillText("Purchases", width - 63, legendY);
}

document.addEventListener("DOMContentLoaded", () => {
  const dataScript = document.getElementById("chart-data");
  const canvas = document.getElementById("activity-chart");
  if (!dataScript || !canvas) {
    return;
  }
  let series = [];
  try {
    series = JSON.parse(dataScript.textContent) || [];
  } catch (_err) {
    series = [];
  }
  drawActivityChart(canvas, series);
});
