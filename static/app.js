const uploadRowsEl = document.getElementById("uploadRows");
const addRowBtn = document.getElementById("addRowBtn");
const uploadAllBtn = document.getElementById("uploadAllBtn");
const globalStatusEl = document.getElementById("globalStatus");
const resultsContainerEl = document.getElementById("resultsContainer");
const lookupMerchantInput = document.getElementById("lookupMerchantInput");
const lookupBtn = document.getElementById("lookupBtn");
const inventoryContainerEl = document.getElementById("inventoryContainer");

addRowBtn.addEventListener("click", () => {
  const idx = uploadRowsEl.children.length + 1;
  const row = document.createElement("div");
  row.className = "upload-row";
  row.innerHTML = `
    <input type="text" class="merchant-input" value="MERCHANT_${idx}" placeholder="Merchant ID" />
    <input type="file" class="file-input" accept=".csv,text/csv" />
  `;
  uploadRowsEl.appendChild(row);
});

async function uploadMerchantFile(merchantId, file) {
  const url = `/api/upload?merchant_id=${encodeURIComponent(merchantId)}`;
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "text/csv" },
    body: file,
  });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function renderResultCard(result) {
  const card = document.createElement("div");
  card.className = "result-card";

  const t = result.timings_ms;
  const errorsHtml =
    result.errors_sample && result.errors_sample.length > 0
      ? `<details>
           <summary>Sample Failed Rows (${result.errors_sample.length} shown of ${result.failed_rows})</summary>
           <ul class="error-list">
             ${result.errors_sample
               .map((e) => `<li>Row ${e.row}: ${escapeHtml(e.reason)}</li>`)
               .join("")}
           </ul>
         </details>`
      : "";

  card.innerHTML = `
    <h3>${escapeHtml(result.merchant_id)}</h3>
    <ul class="stat-list">
      <li><span>Total Rows</span><strong>${result.total_rows.toLocaleString()}</strong></li>
      <li><span>Valid Rows</span><span class="badge-ok">${result.valid_rows.toLocaleString()}</span></li>
      <li><span>Failed Rows</span><span class="badge-err">${result.failed_rows.toLocaleString()}</span></li>
      <li><span>Unique SKUs Updated</span><strong>${result.unique_skus_updated.toLocaleString()} (${result.existing_skus} existing / ${result.new_skus} new)</strong></li>
      <li><span>Stream to Disk</span><span>${t.stream_to_disk} ms</span></li>
      <li><span>Parse &amp; Validate</span><span>${t.parse_and_validate} ms</span></li>
      <li><span>DB Read (1 query)</span><span>${t.db_read} ms</span></li>
      <li><span>DB Write (1 tx)</span><span>${t.db_write} ms</span></li>
      <li><span>End-to-End</span><strong>${t.total} ms</strong></li>
    </ul>
    ${errorsHtml}
  `;
  return card;
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

uploadAllBtn.addEventListener("click", async () => {
  const jobs = [];
  for (const row of uploadRowsEl.querySelectorAll(".upload-row")) {
    const merchantId = row.querySelector(".merchant-input").value.trim();
    const file = row.querySelector(".file-input").files[0];
    if (merchantId && file) {
      jobs.push({ merchantId, file });
    }
  }

  if (jobs.length === 0) {
    globalStatusEl.textContent = "Select at least one CSV file with a Merchant ID.";
    return;
  }

  uploadAllBtn.disabled = true;
  globalStatusEl.textContent = `Uploading ${jobs.length} file(s) in parallel...`;
  resultsContainerEl.innerHTML = "";

  const startAll = performance.now();
  const settled = await Promise.allSettled(
    jobs.map((j) => uploadMerchantFile(j.merchantId, j.file))
  );
  const wallMs = Math.round(performance.now() - startAll);

  settled.forEach((outcome, idx) => {
    if (outcome.status === "fulfilled") {
      resultsContainerEl.appendChild(renderResultCard(outcome.value));
    } else {
      const errCard = document.createElement("div");
      errCard.className = "result-card";
      errCard.innerHTML = `<h3>${escapeHtml(jobs[idx].merchantId)}</h3><p class="badge-err">${escapeHtml(outcome.reason.message)}</p>`;
      resultsContainerEl.appendChild(errCard);
    }
  });

  globalStatusEl.textContent = `Completed ${jobs.length} parallel upload(s) in ${wallMs} ms.`;
  uploadAllBtn.disabled = false;
});

lookupBtn.addEventListener("click", async () => {
  const merchantId = lookupMerchantInput.value.trim();
  if (!merchantId) return;

  inventoryContainerEl.innerHTML = `<p class="muted">Loading inventory...</p>`;
  try {
    const res = await fetch(`/api/inventory?merchant_id=${encodeURIComponent(merchantId)}&limit=50`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

    if (data.items.length === 0) {
      inventoryContainerEl.innerHTML = `<p class="muted">No inventory found for ${escapeHtml(merchantId)}.</p>`;
      return;
    }

    const rowsHtml = data.items
      .map(
        (item) => `
          <tr>
            <td>${escapeHtml(item.sku)}</td>
            <td><strong>${item.balance_qty.toLocaleString()}</strong></td>
            <td>${escapeHtml(item.updated_at)}</td>
          </tr>`
      )
      .join("");

    inventoryContainerEl.innerHTML = `
      <table>
        <thead>
          <tr><th>SKU</th><th>Balance Qty</th><th>Last Updated</th></tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    `;
  } catch (err) {
    inventoryContainerEl.innerHTML = `<p class="badge-err">${escapeHtml(err.message)}</p>`;
  }
});
