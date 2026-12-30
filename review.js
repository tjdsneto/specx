(() => {
	const byId = (id) => document.getElementById(id);
	const status = byId("review-status");
	const diff = byId("review-diff");
	const tree = byId("review-tree");
	const mode = byId("review-mode");
	const impact = byId("review-impact");
	const lineTools = byId("review-line-tools");
	const lineStatus = byId("review-line-selection");
	const copyLines = byId("review-copy-lines");
	const staleBanner = byId("review-stale");
	const refreshDiff = byId("review-refresh-diff");
	const watchStatus = byId("review-watch-status");
	const reviewPage = byId("page-review");
	const lineHint = lineStatus.textContent;
	const WATCH_INTERVAL = 3000;
	const descriptions = {
		local: "Compare the working tree with the main branch, including staged and untracked files.",
		refs: "Compare branches, tags or commits. Use WORKING as Head to include local edits.",
		pr: "Compare the PR head with its merge base, as in GitHub’s Files changed view.",
	};
	let active = null;
	let compareRequest = 0;
	let fileRequest = 0;
	let metaRequest;
	let prsLoaded = false;
	let opened = false;
	let shown = null;
	let lineRange = null;
	let watchParams = null;
	let watchTimer;
	let watchRequest = null;

	function element(tag, text, className) {
		const node = document.createElement(tag);
		if (text != null) node.textContent = text;
		if (className) node.className = className;
		return node;
	}

	async function api(action, params = {}, signal) {
		const response = await fetch(`/api/review/${action}?${new URLSearchParams(params)}`, {signal});
		if (!response.headers.get("Content-Type")?.includes("application/json")) {
			throw new Error("Review needs the Specx server. Start it with python3 serve.py.");
		}
		const data = await response.json();
		if (!response.ok) throw new Error(data.error || "Could not load the comparison.");
		return data;
	}

	function paint() {
		for (const card of document.querySelectorAll(".card[data-pkg], .db-card[data-sql]")) {
			const pkg = card.dataset.pkg;
			const count = pkg && active && Object.hasOwn(active.packages, pkg) ? active.packages[pkg] : 0;
			const table = active?.tables.includes(card.dataset.sql);
			card.classList.toggle("review-touched", Boolean(count || table));
			card.querySelector(".review-badge")?.remove();
			if (count || table) {
				card.append(element("span", count ? `${count} changed ${count === 1 ? "file" : "files"}` : "Schema changed", "review-badge"));
			}
		}
	}

	function setLineRange(side, anchor, focus = anchor) {
		lineRange = side ? {side, anchor, start: Math.min(anchor, focus), end: Math.max(anchor, focus)} : null;
		describeLineRange();
		for (const cell of diff.querySelectorAll(".review-line[data-line]")) {
			const n = Number(cell.dataset.line);
			const selected = !!lineRange && side === cell.dataset.side && n >= lineRange.start && n <= lineRange.end;
			cell.classList.toggle("line-selected", selected);
			cell.firstElementChild.setAttribute("aria-pressed", String(selected));
		}
	}

	function oldWorkingLines() {
		return shown?.stale && lineRange?.side === "new" && shown.head === "WORKING";
	}

	function describeLineRange() {
		copyLines.disabled = !lineRange || oldWorkingLines();
		if (!lineRange) lineStatus.textContent = lineHint;
		else if (oldWorkingLines()) lineStatus.textContent = "Selected working-tree lines may have moved. Refresh before copying.";
		else {
			const {side, start, end} = lineRange;
			lineStatus.textContent = `${side === "old" ? "Base" : "Head"} ${start === end ? `line ${start}` : `lines ${start}–${end}`}`;
		}
	}

	function clearLineTools() {
		shown = null;
		setLineRange();
		lineTools.hidden = true;
		staleBanner.hidden = true;
	}

	function updateShown(hasNewVersion = false) {
		if (!shown || shown.head !== "WORKING") return;
		const row = active.files.find(({path}) => path === shown.file.path);
		shown.stale ||= hasNewVersion || active.base !== shown.base || !row ||
			row.version !== shown.file.version || row.oldPath !== shown.file.oldPath || row.status !== shown.file.status;
		if (!shown.stale) return;
		const message = !row ? "File is no longer in the changed-files list."
			: active.base !== shown.base ? "The comparison base changed."
			: "File changed on disk.";
		staleBanner.hidden = false;
		const node = byId("review-stale-message");
		if (node.textContent !== message) node.textContent = message;
		describeLineRange();
	}

	diff.addEventListener("click", (event) => {
		const gutter = event.target.closest("button.review-num");
		if (!gutter || !shown) return;
		const {side, line} = gutter.parentElement.dataset;
		const number = Number(line);
		setLineRange(side, event.shiftKey && lineRange?.side === side ? lineRange.anchor : number, number);
		window.getSelection()?.removeAllRanges();
	});

	document.addEventListener("selectionchange", () => {
		const selection = window.getSelection();
		if (!shown || !selection || selection.isCollapsed) return;
		const cell = (node) => (node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement)
			?.closest(".review-line[data-line]");
		const start = cell(selection.anchorNode);
		const end = cell(selection.focusNode);
		if (!start || !end || !diff.contains(start) || !diff.contains(end)) return;
		if (start.dataset.side !== end.dataset.side) {
			setLineRange();
			lineStatus.textContent = "Select lines on one side of the diff.";
			return;
		}
		setLineRange(start.dataset.side, Number(start.dataset.line), Number(end.dataset.line));
	});

	copyLines.addEventListener("click", async () => {
		const range = lineRange;
		if (!shown || !range || oldWorkingLines()) return;
		const {side, start, end} = range;
		const path = side === "old" ? shown.file.oldPath : shown.file.path;
		const revision = side === "old" ? shown.base : shown.head;
		const location = `${start}${start === end ? "" : `-${end}`}`;
		const reference = `${shown.root}/${path}:${location}${revision === "WORKING" ? "" : ` (Git commit ${revision})`}`;
		try {
			await navigator.clipboard.writeText(reference);
			if (lineRange === range) lineStatus.textContent = `Copied ${side === "old" ? "base" : "head"} ${start === end ? "line" : "lines"} ${location}.`;
		} catch {
			if (lineRange === range) lineStatus.textContent = "Clipboard unavailable. Copy this reference manually: " + reference;
		}
	});

	function reset() {
		stopWatching();
		watchParams = null;
		watchStatus.hidden = true;
		active = null;
		++fileRequest;
		clearLineTools();
		paint();
		tree.replaceChildren();
		impact.hidden = true;
		impact.replaceChildren();
		byId("review-clear").hidden = true;
		byId("review-file-count").textContent = "Changed files";
		byId("review-file-title").textContent = "Side-by-side diff";
		diff.textContent = "Select a changed file to inspect its hunks.";
	}

	function renderImpact(data) {
		impact.replaceChildren();
		const packages = Object.keys(data.packages).length;
		const tableCount = data.tables.length;
		const onMap = new Set(DATA.tables.map((table) => table.sql));
		const offMap = data.tables.filter((name) => !onMap.has(name));
		const link = (text, page) => {
			const button = element("button", text, "review-impact-link");
			button.type = "button";
			button.addEventListener("click", () => showPage(page));
			return button;
		};
		impact.hidden = !packages && !tableCount && !data.schemaUnavailable;
		if (packages) impact.append(link(`${packages} changed ${packages === 1 ? "package" : "packages"} → Map`, "map"));
		if (tableCount) impact.append(link(`${tableCount} schema ${tableCount === 1 ? "change" : "changes"} → Database`, "db"));
		if (offMap.length) impact.append(element("span", `Not on the current database map: ${offMap.join(", ")}.`));
		if (data.schemaUnavailable) impact.append(element("span", "Some schema changes could not be mapped."));
	}

	function renderTree(files) {
		const closed = new Set([...tree.querySelectorAll("details:not([open])")].map((dir) => dir.dataset.path));
		const scroller = tree.parentElement;
		const scroll = scroller.scrollTop;
		const focused = document.activeElement;
		const fileFocus = focused?.closest(".review-file");
		const dirFocus = focused?.closest("summary");
		let restoreFocus;
		const root = { dirs: new Map(), files: [] };
		files.forEach((file) => {
			const parts = file.path.split("/");
			const name = parts.pop();
			let dir = root;
			for (const part of parts) {
				if (!dir.dirs.has(part)) dir.dirs.set(part, { dirs: new Map(), files: [] });
				dir = dir.dirs.get(part);
			}
			dir.files.push({ name, file });
		});
		function render(dir, host, prefix = "") {
			for (const [name, child] of dir.dirs) {
				const path = prefix + name;
				const group = element("details");
				group.dataset.path = path;
				group.open = !closed.has(path);
				const summary = element("summary", name);
				if (dirFocus?.parentElement.dataset.path === path && tree.contains(dirFocus)) restoreFocus = summary;
				group.append(summary);
				render(child, group, `${path}/`);
				host.append(group);
			}
			for (const {name, file} of dir.files) {
				const button = element("button", null, "review-file");
				button.type = "button";
				button.title = file.path;
				button.setAttribute("aria-pressed", String(file.path === shown?.file.path));
				if (fileFocus?.title === file.path && tree.contains(fileFocus)) restoreFocus = button;
				button.append(element("span", file.status, `review-kind status-${file.status}`), element("span", name));
				button.addEventListener("click", () => openPath(file.path));
				host.append(button);
			}
		}
		const content = document.createDocumentFragment();
		render(root, content);
		tree.replaceChildren(content);
		scroller.scrollTop = scroll;
		restoreFocus?.focus({preventScroll: true});
	}

	function openPath(path) {
		const index = active.files.findIndex((file) => file.path === path);
		if (index < 0) return;
		return openFile(active.files[index], index);
	}

	async function openFile(file, index) {
		const request = ++fileRequest;
		const {token, base, head, root} = active;
		clearLineTools();
		shown = {file, base, head, root, stale: false};
		for (const button of tree.querySelectorAll(".review-file")) {
			button.setAttribute("aria-pressed", String(button.title === file.path));
		}
		byId("review-file-title").textContent = file.oldPath !== file.path ? `${file.oldPath} → ${file.path}` : file.path;
		diff.textContent = "Loading diff…";
		try {
			const data = await api("file", {token, index});
			if (request !== fileRequest) return;
			if (data.stale) {
				diff.textContent = "Refresh to see the latest diff.";
				updateShown(true);
				return;
			}
			if (data.notice) {
				diff.textContent = data.notice;
				updateShown();
				return;
			}
			const grid = element("div", null, "review-grid");
			grid.append(element("div", "Base", "review-side"), element("div", "Head", "review-side"));
			for (const hunk of data.hunks) {
				grid.append(element("div", `@@ −${hunk.left} +${hunk.right} @@`, "review-hunk"));
				for (const [oldNumber, oldLine, newNumber, newLine, changed] of hunk.rows) {
					for (const [number, line, side] of [[oldNumber, oldLine, "removed"], [newNumber, newLine, "added"]]) {
						const cell = element("div", null, `review-line${number == null ? " gap" : changed ? ` ${side}` : ""}`);
						const text = line.replace(/\r?\n$/, "");
						const code = element("code", text);
						if (/\.(?:[cm]?[jt]sx?|json)$/.test(side === "removed" ? file.oldPath : file.path)) {
							code.innerHTML = highlightLines(text).join("\n");
						}
						if (number != null && !line.endsWith("\n")) code.append(element("span", " ↵ missing", "review-eof"));
						const gutter = element(number == null ? "span" : "button", number, "review-num");
						if (number != null) {
							const old = side === "removed";
							cell.dataset.side = old ? "old" : "new";
							cell.dataset.line = number;
							gutter.type = "button";
							gutter.setAttribute("aria-label", `${old ? "Base" : "Head"} line ${number}`);
							gutter.setAttribute("aria-pressed", "false");
						}
						cell.append(gutter, code);
						grid.append(cell);
					}
				}
			}
			diff.replaceChildren(grid);
			lineTools.hidden = false;
			describeLineRange();
			updateShown();
		} catch (error) {
			if (request === fileRequest) diff.textContent = error.message;
		}
	}

	function treeSignature(files) {
		return JSON.stringify(files.map(({path, status, oldPath}) => [path, status, oldPath]));
	}

	function applyComparison(data) {
		const rebuild = !active || treeSignature(active.files) !== treeSignature(data.files);
		active = data;
		const count = data.files.length;
		const summary = `${data.baseLabel} (${data.base.slice(0, 9)}) → ${data.head === "WORKING" ? "Working tree" : data.head.slice(0, 9)} · ${count ? `${count} changed ${count === 1 ? "file" : "files"}` : "No changes"}`;
		if (status.textContent !== summary) status.textContent = summary;
		byId("review-file-count").textContent = `Changed files (${count})`;
		byId("review-clear").hidden = false;
		paint();
		renderImpact(data);
		if (rebuild) renderTree(data.files);
		if (shown) updateShown();
		else if (count) openPath(tree.querySelector("button").title);
		else diff.textContent = "These versions have no file changes.";
	}

	function stopWatching() {
		clearTimeout(watchTimer);
		watchRequest?.controller.abort();
		watchRequest = null;
	}

	function shouldWatch() {
		return watchParams !== null && !reviewPage.hidden && !document.hidden;
	}

	function watchMessage(text) {
		if (watchStatus.textContent !== text) watchStatus.textContent = text;
		watchStatus.hidden = false;
	}

	function checkWorking() {
		clearTimeout(watchTimer);
		if (!shouldWatch()) return Promise.resolve(false);
		if (watchRequest) return watchRequest.promise;
		const controller = new AbortController();
		const request = {controller};
		watchRequest = request;
		request.promise = (async () => {
			try {
				const data = await api("changes", {...watchParams, known: active.token}, controller.signal);
				if (watchRequest !== request) return false;
				if (!data.unchanged) applyComparison(data);
				watchMessage("Live changes · checked every 3 seconds while Review is visible");
				return true;
			} catch (error) {
				if (watchRequest === request && error.name !== "AbortError") {
					watchMessage(`Could not check for changes. Retrying… ${error.message}`);
				}
				return false;
			} finally {
				if (watchRequest === request) {
					watchRequest = null;
					if (shouldWatch()) watchTimer = setTimeout(checkWorking, WATCH_INTERVAL);
				}
			}
		})();
		return request.promise;
	}

	function syncWatch() {
		if (shouldWatch()) checkWorking();
		else stopWatching();
	}

	new MutationObserver(syncWatch).observe(reviewPage, {attributes: true, attributeFilter: ["hidden"]});
	document.addEventListener("visibilitychange", syncWatch);
	window.addEventListener("focus", syncWatch);
	window.addEventListener("pagehide", stopWatching);
	window.addEventListener("pageshow", syncWatch);

	refreshDiff.addEventListener("click", async () => {
		const previous = shown;
		if (!previous) return;
		refreshDiff.disabled = true;
		try {
			if (!await checkWorking() || shown !== previous) return;
			const path = previous.file.path;
			if (active.files.some((file) => file.path === path)) await openPath(path);
			else {
				clearLineTools();
				byId("review-file-title").textContent = "Side-by-side diff";
				diff.textContent = "This file is no longer changed. Select another file to see its diff.";
			}
		} finally {
			refreshDiff.disabled = false;
		}
	});

	function updateMode() {
		const refs = mode.value === "refs";
		const pr = mode.value === "pr";
		byId("review-refs").hidden = !refs;
		byId("review-pr-field").hidden = !pr;
		byId("review-pr").disabled = !pr;
		byId("review-pr").required = pr;
		if (pr) loadPrOptions();
	}

	mode.addEventListener("change", () => {
		++compareRequest;
		reset();
		updateMode();
		status.textContent = descriptions[mode.value];
	});
	updateMode();
	byId("review-clear").addEventListener("click", () => {
		++compareRequest;
		reset();
		status.textContent = descriptions[mode.value];
	});

	byId("review-form").addEventListener("submit", async (event) => {
		event.preventDefault();
		const request = ++compareRequest;
		reset();
		status.textContent = "Loading comparison…";
		const params = mode.value === "pr" ? {pr: byId("review-pr").value.trim()}
			: mode.value === "refs" ? {
				base: byId("review-base").value.trim(), head: byId("review-head").value.trim(),
				mode: byId("review-merge-base").checked ? "merge-base" : "tips",
			} : {};
		try {
			const data = await api("changes", params);
			if (request !== compareRequest) return;
			applyComparison(data);
			if (data.head === "WORKING") {
				watchParams = params;
				watchMessage("Live changes · checked every 3 seconds while Review is visible");
				if (shouldWatch()) watchTimer = setTimeout(checkWorking, WATCH_INTERVAL);
			}
		} catch (error) {
			if (request === compareRequest) status.textContent = error.message;
		}
	});

	function fillOptions(id, entries) {
		byId(id).replaceChildren(...entries.map(([value, label]) => {
			const option = element("option");
			option.value = value;
			if (label) option.label = label;
			return option;
		}));
	}

	function loadMeta() {
		metaRequest ??= api("meta").then((data) => {
			fillOptions("review-ref-options", data.refs.map((ref) => [ref]));
			return data;
		}).catch(() => { metaRequest = null; });
		return metaRequest;
	}

	async function loadPrOptions() {
		if (prsLoaded) return;
		const meta = await loadMeta();
		if (!meta?.hasOrigin || prsLoaded) return;
		prsLoaded = true;
		try {
			const prs = await api("prs");
			fillOptions("review-pr-options", prs.map((pr) => [
				pr.url, `#${pr.number} ${pr.title} (${pr.baseRefName} ← ${pr.headRefName})`,
			]));
		} catch {
			prsLoaded = false; // The URL field still works without suggestions.
		}
	}

	document.querySelector('[data-page="review"]').addEventListener("click", () => {
		loadMeta();
		if (!opened) {
			opened = true;
			byId("review-form").requestSubmit();
		}
	});
})();
