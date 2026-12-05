const textWorkbench = {
    mode: localStorage.getItem('doctodata:mode') === 'text' ? 'text' : 'ai',
    sources: [],
    selectedSources: new Set(),
    selectedExports: new Set(),
    workflows: [],
    exports: [],
    selected: null,
    drafts: new Map(),
    models: new Map(),
    modelRequests: new Map(),
    downloads: new Map(),
    ocrStatus: null,
    revision: 0,
    timer: null,
    loaded: false,
    uploading: null,
    starting: null,
};
const textFormats = {pdf: 'PDF', docx: 'Word (.docx)', md: 'Markdown (.md)', txt: 'Text (.txt)'};
const textMethods = {llm: 'LLM transcription', ocr: 'Classic OCR'};
const textWorkflowRunning = workflow => ['running', 'stopping'].includes(workflow?.status);
const textFileCount = count => count === 1 ? t('1 file') : t('{0} files', count);

function textModeActive() {
    return textWorkbench.mode === 'text';
}

function textWorkspaceQuery(wid = state.workspaceId) {
    return '?workspace_id=' + encodeURIComponent(wid);
}

function activeTextWorkflow() {
    return textWorkbench.workflows.find(workflow => workflow.id === textWorkbench.selected);
}

function workflowDraft(workflow) {
    if (!textWorkbench.drafts.has(workflow.id)) {
        const settings = state.settings;
        const provider = workflow.provider || settings.vision_provider || settings.provider;
        let saved;
        try { saved = JSON.parse(localStorage.getItem('workflow-draft:' + workflow.id)); } catch {}
        textWorkbench.drafts.set(workflow.id, {
            format: workflow.format || '',
            method: workflow.method || '',
            provider,
            model: workflow.model || (provider === settings.vision_provider ? settings.vision_model : ''),
            languages: workflow.languages || [...new Set(['eng', 'rus', ...(settings.ocr_languages || '').split('+').filter(Boolean)])].join('+'),
            ...saved,
        });
    }
    return textWorkbench.drafts.get(workflow.id);
}

function saveWorkflowDraft(workflow, draft) {
    localStorage.setItem('workflow-draft:' + workflow.id, JSON.stringify(draft));
}

function resetTextWorkspace() {
    clearTimeout(textWorkbench.timer);
    textWorkbench.revision++;
    Object.assign(textWorkbench, {sources: [], selectedSources: new Set(), selectedExports: new Set(),
        workflows: [], exports: [], selected: null, loaded: false});
    renderTextWorkbench();
}

async function refreshTextWorkspace() {
    clearTimeout(textWorkbench.timer);
    const wid = state.workspaceId;
    if (!wid || !textModeActive()) return;
    const revision = ++textWorkbench.revision;
    try {
        const result = await api('text-workflows' + textWorkspaceQuery(wid));
        if (revision !== textWorkbench.revision) return;
        const prior = activeTextWorkflow();
        const previousSources = new Set(textWorkbench.sources.map(source => source.id));
        const sourceIds = new Set(result.sources.map(source => source.id));
        for (const id of textWorkbench.selectedSources) {
            if (!sourceIds.has(id)) textWorkbench.selectedSources.delete(id);
        }
        for (const id of sourceIds) {
            if (!previousSources.has(id)) textWorkbench.selectedSources.add(id);
        }
        const unchanged = textWorkbench.loaded && previousSources.size === sourceIds.size &&
            [...sourceIds].every(id => previousSources.has(id)) &&
            result.workflows.length === textWorkbench.workflows.length &&
            result.workflows.every((item, index) => {
                const previous = textWorkbench.workflows[index];
                return item.id === previous.id && item.status === previous.status && item.title === previous.title;
            });
        Object.assign(textWorkbench, result, {loaded: true});
        if (!activeTextWorkflow()) {
            const saved = localStorage.getItem('workflow:' + wid);
            textWorkbench.selected = (result.workflows.find(item => item.id === saved) || result.workflows[0])?.id || null;
        }
        // Keep focused inputs and the sidebar intact while progress changes.
        if (unchanged && activeTextWorkflow()?.id === prior?.id) {
            renderTextOutput(activeTextWorkflow());
        } else {
            renderTextWorkbench();
        }
        if (result.workflows.some(textWorkflowRunning)) {
            textWorkbench.timer = setTimeout(refreshTextWorkspace, 1000);
        }
    } catch (error) {
        if (revision !== textWorkbench.revision) return;
        toast(error.message);
        textWorkbench.timer = setTimeout(refreshTextWorkspace, 3000);
    }
}

function selectTextWorkflow(id, closeExplorer = true) {
    textWorkbench.selected = id;
    localStorage.setItem('workflow:' + state.workspaceId, id);
    renderTextWorkbench();
    if (closeExplorer) panelLayout.closeMobileExplorer();
}

function setAppMode(mode) {
    textWorkbench.mode = mode;
    localStorage.setItem('doctodata:mode', mode);
    document.querySelector('.app-layout').dataset.mode = mode;
    panelLayout.refresh();
    $$('[data-app-mode]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.appMode === mode)));
    if (textModeActive()) {
        renderTextWorkbench();
        if (state.workspaceId) refreshTextWorkspace();
    } else {
        clearTimeout(textWorkbench.timer);
        textWorkbench.revision++;
    }
}

function textChoices(entries, key, value, disabled, label) {
    return `<div class="workflow-choices" role="group" aria-label="${esc(t(label))}">${Object.entries(entries).map(([id, name]) =>
        `<button type="button" data-choice="${key}" value="${id}" aria-pressed="${id === value}" ${disabled ? 'disabled' : ''}>${esc(t(name))}</button>`
    ).join('')}</div>`;
}

function workflowModelKey(profile) {
    return JSON.stringify([profile.id, profile.protocol, profile.base_url]);
}

function refreshWorkflowModelInventory(baseUrl) {
    for (const profile of state.settings.providers) {
        if (profile.protocol !== 'ollama' || profile.base_url !== baseUrl) continue;
        const key = workflowModelKey(profile);
        textWorkbench.models.delete(key);
        textWorkbench.modelRequests.delete(key);
    }
    renderTextWorkbench();
}

function workflowModelAcceptsImages(profile, model) {
    return !profile?.text_only_models?.includes(model.toLowerCase());
}

function workflowModelOptions(profile, selectedModel) {
    const cached = profile && textWorkbench.models.get(workflowModelKey(profile));
    const option = (model, label = model) =>
        `<option value="${esc(model)}" ${model === selectedModel ? 'selected' : ''}>${esc(label)}</option>`;
    const group = (label, options) => options.length
        ? `<optgroup label="${esc(t(label))}">${options.join('')}</optgroup>` : '';
    const placeholder = `<option value="">${t('Choose a model…')}</option>`;
    if (profile?.protocol === 'ollama') {
        if (!cached) return placeholder + (selectedModel ? option(selectedModel) : '');
        const downloaded = group('OCR-compatible · Downloaded', cached.ocr.map(name => option(name)));
        const downloadable = group('OCR-compatible · Downloadable', cached.downloadable.map(entry => option(entry.name, `${entry.label} · ${entry.name}`)));
        return placeholder + downloaded + downloadable + group('Vision models', cached.vision.map(name => option(name)));
    }
    const visionModel = profile?.id === state.settings.vision_provider ? state.settings.vision_model : '';
    const models = [...new Set([selectedModel, profile?.suggested_vision_model, visionModel, profile?.model, ...(cached || [])].filter(Boolean))];
    const compatible = models.filter(model => workflowModelAcceptsImages(profile, model));
    const selectedTextModel = selectedModel && !workflowModelAcceptsImages(profile, selectedModel)
        ? option(selectedModel, t('{0} (text only)', selectedModel)) : '';
    return placeholder + selectedTextModel + group('Vision models', compatible.map(name => option(name))) +
        `<option value="" data-custom-model>${t('+ Add new model')}</option>`;
}

function bindWorkflowModelPicker(draft, selected, disabled, updateFormatStep) {
    const providerPicker = $('#workflow-provider');
    const modelPicker = $('#workflow-model');
    const fetchButton = $('#workflow-fetch-models');
    const pullButton = $('#workflow-pull-model');
    const status = $('#workflow-model-status');
    const downloadProgress = $('#workflow-pull-progress');
    const bar = downloadProgress.querySelector('progress');
    const downloadLabel = downloadProgress.querySelector('span');
    const cancelButton = $('#workflow-cancel-model-pull');
    const currentProfile = () => state.settings.providers?.find(item => item.id === draft.provider);
    const downloadKey = (profile, model) => JSON.stringify([workflowModelKey(profile), model]);

    function updateDownloadProgress() {
        if (!modelPicker.isConnected) return;
        const profile = currentProfile();
        const progress = profile && textWorkbench.downloads.get(downloadKey(profile, draft.model));
        downloadProgress.hidden = !progress;
        if (!progress) return;
        cancelButton.disabled = !progress.active || progress.cancelling || progress.requestingCancel;
        if (progress.total > 0) {
            bar.max = progress.total;
            bar.value = progress.completed;
        } else {
            bar.removeAttribute('value');
        }
        if (progress.cancelling || progress.requestingCancel) {
            downloadLabel.textContent = t('Cancelling download…');
        } else if (progress.total > 0) {
            const size = new Intl.NumberFormat(document.documentElement.lang, {maximumFractionDigits: 1});
            downloadLabel.textContent = t('{0} of {1} MB', size.format(progress.completed / 1e6), size.format(progress.total / 1e6));
        } else {
            downloadLabel.textContent = t('Preparing model download…');
        }
    }
    textWorkbench.updateDownloadProgress = updateDownloadProgress;

    function update() {
        if (!modelPicker.isConnected) return;
        const profile = currentProfile();
        const key = profile && workflowModelKey(profile);
        const pending = key && textWorkbench.modelRequests.get(key);
        const cached = key && textWorkbench.models.get(key);
        const local = profile?.protocol === 'ollama';
        const installed = local && cached && [...cached.ocr, ...cached.vision].includes(draft.model);
        const download = local && cached && cached.downloadable.some(entry => entry.name === draft.model);
        const pulling = profile && textWorkbench.downloads.has(downloadKey(profile, draft.model));
        modelPicker.innerHTML = workflowModelOptions(profile, draft.model);
        modelPicker.disabled = disabled || !profile || (local && !cached);
        fetchButton.disabled = disabled || !profile || pending instanceof Promise;
        fetchButton.textContent = t(pending instanceof Promise ? 'Loading models…' : 'Fetch models');
        pullButton.hidden = !download && !pulling;
        pullButton.disabled = disabled || pulling;
        pullButton.textContent = t(pulling ? 'Downloading model…' : 'Download model');
        status.textContent = !workflowModelAcceptsImages(profile, draft.model) && draft.format !== 'pdf'
            ? t('{0} does not accept images on DeepSeek. Choose deepseek-flash for image transcription.', draft.model)
            : typeof pending === 'string' ? pending
            : local && cached && !cached.ocr.length && !cached.vision.length ? t('No compatible models installed.') : '';
        updateDownloadProgress();
        updateFormatStep(local ? Boolean(installed) : Boolean(draft.model));
    }

    async function fetchModels({automatic = false} = {}) {
        const profile = currentProfile();
        if (!profile || disabled) return;
        const local = profile.protocol === 'ollama';
        const key = workflowModelKey(profile);
        const pending = textWorkbench.modelRequests.get(key);
        if (automatic && (!local || textWorkbench.models.has(key) || typeof pending === 'string')) return;
        if (pending instanceof Promise) {
            await pending;
            update();
            return;
        }
        const task = (async () => {
            try {
                const catalog = local ? await api('text-models', {provider: profile.id})
                    : await api('models', {...profile, provider: profile.id, image_input: true});
                if (textWorkbench.modelRequests.get(key) !== task) return;
                textWorkbench.models.set(key, catalog);
                textWorkbench.modelRequests.delete(key);
            } catch (error) {
                if (textWorkbench.modelRequests.get(key) === task) textWorkbench.modelRequests.set(key, error.message);
            }
        })();
        textWorkbench.modelRequests.set(key, task);
        update();
        await task;
        update();
    }

    providerPicker.onchange = event => {
        draft.provider = event.target.value;
        draft.model = draft.provider === state.settings.vision_provider
            ? state.settings.vision_model : currentProfile()?.suggested_vision_model || '';
        saveWorkflowDraft(selected, draft);
        update();
        fetchModels({automatic: true});
    };
    modelPicker.onchange = () => {
        if (modelPicker.selectedOptions[0]?.hasAttribute('data-custom-model')) {
            const name = window.prompt(t('Enter an image-capable model name'), draft.model)?.trim();
            if (name?.length > 200) toast(t('Enter a model name of up to 200 characters.'));
            else if (name) draft.model = name;
        } else {
            draft.model = modelPicker.value;
        }
        saveWorkflowDraft(selected, draft);
        update();
    };
    fetchButton.onclick = () => fetchModels();
    cancelButton.onclick = async () => {
        const profile = currentProfile(), model = draft.model;
        const progress = textWorkbench.downloads.get(downloadKey(profile, model));
        if (!progress?.active || progress.cancelling || progress.requestingCancel) return;
        progress.requestingCancel = true;
        updateDownloadProgress();
        try {
            const response = await api('text-models/cancel', {provider: profile.id, base_url: profile.base_url, model});
            progress.cancelling = response.cancelled;
        } catch (error) {
            toast(error.message);
        } finally {
            progress.requestingCancel = false;
            textWorkbench.updateDownloadProgress?.();
        }
    };
    pullButton.onclick = async () => {
        const profile = currentProfile(), model = draft.model;
        const key = downloadKey(profile, model);
        const request = {provider: profile.id, base_url: profile.base_url, model};
        if (textWorkbench.downloads.has(key)) return;
        const progress = {};
        textWorkbench.downloads.set(key, progress);
        update();
        let timer;
        const poll = async () => {
            try {
                const state = await api('text-models/pull-status', request);
                if ('total' in state) {
                    Object.assign(progress, state, {active: true, cancelling: progress.cancelling || state.cancelling});
                    textWorkbench.updateDownloadProgress?.();
                }
            } catch {
                // The download request reports failures independently of progress polling.
            } finally {
                if (textWorkbench.downloads.get(key) === progress) timer = setTimeout(poll, 500);
            }
        };
        timer = setTimeout(poll, 250);
        try {
            const catalog = await api('text-models/pull', request);
            if (catalog.cancelled) {
                toast(t('Model download cancelled.'));
            } else {
                textWorkbench.models.set(workflowModelKey(profile), catalog);
                textWorkbench.modelRequests.delete(workflowModelKey(profile));
                toast(t('Model downloaded.'));
            }
        } catch (error) { toast(error.message); }
        finally {
            textWorkbench.downloads.delete(key);
            clearTimeout(timer);
            textWorkbench.updateDownloadProgress?.();
            if (activeTextWorkflow() && textModeActive() && !modelPicker.isConnected) {
                renderTextWorkbench();
            } else {
                update();
            }
        }
    };
    update();
    fetchModels({automatic: true});
}

function renderTextWorkbench() {
    if (!textModeActive()) return;
    const {sources, selectedSources, workflows, loaded, uploading, starting} = textWorkbench;
    const selected = activeTextWorkflow();
    const isUploading = uploading === state.workspaceId && !!uploading;
    const canCreate = selectedSources.size > 0;
    $('#new-workflow').disabled = !canCreate || isUploading;
    $('#workflow-upload').disabled = isUploading || (!!state.workspaceId && !loaded);
    $('#workflow-document').innerHTML = sources.map(source => `<div class="document-item">
        <input type="checkbox" class="doc-checkbox" data-workflow-source="${esc(source.id)}"
            aria-label="${esc(t('Select {0}', source.name))}" ${selectedSources.has(source.id) ? 'checked' : ''}>
        <span class="file-icon">${esc(source.name.split('.').pop().toUpperCase())}</span>
        <div class="doc-info"><div class="doc-name" title="${esc(source.name)}">${esc(source.name)}</div>
        <div class="doc-meta">${t("{0} KB", Math.max(1, Math.round(source.size / 1024)))}</div></div>
        <button class="icon-button" data-remove-text-source="${esc(source.id)}" aria-label="${t('Remove source')}" title="${t('Remove source')}">×</button>
    </div>`).join('') + (isUploading ? `<p class="sidebar-empty" role="status">${t('Uploading documents…')}</p>` : '');
    $$('[data-workflow-source]').forEach(input => input.onchange = () => {
        if (input.checked) selectedSources.add(input.dataset.workflowSource);
        else selectedSources.delete(input.dataset.workflowSource);
        renderTextWorkbench();
        $(`[data-workflow-source="${input.dataset.workflowSource}"]`)?.focus();
    });
    $$('[data-remove-text-source]').forEach(button => button.onclick = () => removeTextSource(button.dataset.removeTextSource));
    $('#workflow-list').innerHTML = workflows.map(workflow => `<div class="session-row ${workflow.id === selected?.id ? 'active' : ''}">
        <button class="session-item" data-workflow="${workflow.id}" ${workflow.id === selected?.id ? 'aria-current="true"' : ''}>
            ${icon('files')}<span>${esc(workflow.title === 'New workflow' ? t(workflow.title) : workflow.title)}</span>
        </button>
        <button class="icon-button session-more" data-workflow-edit="${workflow.id}" aria-label="${t('Manage workflow')}">•••</button>
    </div>`).join('');
    $$('[data-workflow]').forEach(button => button.onclick = () => selectTextWorkflow(button.dataset.workflow));
    $$('[data-workflow-edit]').forEach(button => button.onclick = () => editTextWorkflow(button.dataset.workflowEdit));
    if (!selected) {
        const loading = state.workspaceId && !loaded;
        $('#workflow-flow').innerHTML = `<section class="workflow-empty">
            ${icon('files')}<h1>${t('Text Extraction')}</h1>
            <p>${t(loading ? 'Loading workflows…' : canCreate ? 'Create a workflow for the selected documents.' : sources.length ? 'Select documents for a new workflow.' : 'Add documents to start a text extraction workflow.')}</p>
            ${loading ? '' : `<button class="button" id="workflow-empty-action">${t(canCreate ? 'New workflow' : 'Add document')}</button>`}
        </section>`;
        $('#workflow-empty-action')?.addEventListener('click', canCreate ? createTextWorkflow : chooseTextSource);
        renderTextOutput(null);
        return;
    }
    const draft = workflowDraft(selected);
    const running = textWorkflowRunning(selected) || starting === selected.id;
    const runSources = textWorkflowRunning(selected) ? new Set(selected.source_ids) : selectedSources;
    const workflowSources = sources.filter(source => runSources.has(source.id));
    const disabled = running || !workflowSources.length;
    const languagePicker = () => `${ocrLanguagePicker('workflow-languages')}
        <p id="workflow-ocr-status" class="workflow-model-mode" role="status">${t('Checking local OCR…')}</p>`;
    let settings = '';
    if (draft.method === 'llm') {
        const profiles = state.settings.providers || [];
        settings = `<div class="workflow-engine">
            <label>${t('Model provider')}<select id="workflow-provider" ${disabled ? 'disabled' : ''}>${profiles.map(profile =>
                `<option value="${esc(profile.id)}" ${draft.provider === profile.id ? 'selected' : ''}>${esc(profile.name)}</option>`).join('')}</select></label>
            <label>${t('Image-capable model')}<select id="workflow-model" ${disabled ? 'disabled' : ''}></select></label>
            <button type="button" class="button" id="workflow-fetch-models">${t('Fetch models')}</button>
            <button type="button" class="button" id="workflow-pull-model" hidden>${t('Download model')}</button>
        </div><div id="workflow-pull-progress" class="workflow-pull-progress" hidden>
            <progress aria-label="${t('Downloading model…')}"></progress><span role="status"></span>
            <button type="button" class="button" id="workflow-cancel-model-pull" disabled>${t('Cancel download')}</button>
        </div><p id="workflow-model-status" class="workflow-model-mode" role="status"></p>`;
    } else if (draft.method === 'ocr') {
        settings = languagePicker();
    }
    $('#workflow-flow').innerHTML = `<div class="workflow-graph">
        <div class="workflow-source" title="${esc(workflowSources.map(source => source.name).join(' · '))}">
            ${icon('files')}<strong>${textFileCount(workflowSources.length)}</strong></div>
        ${!running && !workflowSources.length ? `<p class="notice">${t('Select source files to run this workflow.')}</p>` : ''}
        <div class="workflow-connector" aria-hidden="true"></div>
        <section class="workflow-card">
            <h2>${t('Processing method')}</h2>
            ${textChoices(textMethods, 'method', draft.method, disabled, 'Processing method')}
            ${settings}
        </section>
        <div id="workflow-format-step" hidden>
            <div class="workflow-connector" aria-hidden="true"></div>
            <section class="workflow-card">
                <h2>${t('Output format')}</h2>
                ${textChoices(textFormats, 'format', draft.format, disabled, 'Output format')}
                <p id="workflow-model-mode" class="workflow-model-mode" hidden></p>
                ${draft.method === 'llm' && draft.format === 'pdf' ? languagePicker() : ''}
            </section>
            ${running ? '' : `<button type="button" id="start-workflow" class="button workflow-start" ${disabled || !draft.format ? 'disabled' : ''}>
                ${t('Start conversion')}
            </button>`}
        </div>
        ${running ? `<button type="button" id="stop-workflow" class="button workflow-start" ${selected.status !== 'running' ? 'disabled' : ''}>
            ${t(selected.status === 'stopping' ? 'Stopping…' : starting === selected.id && selected.status !== 'running' ? 'Processing…' : 'Stop extraction')}
        </button>` : ''}
    </div>`;
    $$('#workflow-flow [data-choice]').forEach(button => button.onclick = () => {
        draft[button.dataset.choice] = button.value;
        saveWorkflowDraft(selected, draft);
        renderTextWorkbench();
        $(`[data-choice="${button.dataset.choice}"][value="${button.value}"]`)?.focus();
    });
    const updateFormatStep = ready => {
        $('#workflow-format-step').hidden = !(draft.method === 'ocr' || (draft.method === 'llm' && ready));
        const startButton = $('#start-workflow');
        const profile = state.settings.providers?.find(item => item.id === draft.provider);
        if (startButton && draft.method === 'llm' && draft.format !== 'pdf' && !workflowModelAcceptsImages(profile, draft.model)) {
            startButton.disabled = true;
        } else if (startButton) {
            startButton.disabled = disabled || !draft.format;
        }
        const hint = $('#workflow-model-mode');
        const lightOnOCR3 = draft.method === 'llm' && /(?:^|\/)lightonocr-3(?=$|[-:])/i.test(draft.model);
        const localPDF = draft.method === 'llm' && draft.format === 'pdf';
        hint.hidden = !(localPDF || (lightOnOCR3 && draft.format));
        if (localPDF) {
            hint.textContent = t('Searchable PDF uses local OCR to align each word with the scan.');
        } else if (!hint.hidden) {
            hint.textContent = t(draft.format === 'docx'
                ? 'DocToData requests grounding from LightOnOCR for block positions.'
                : 'LightOnOCR uses image-only transcription.');
        }
    };
    if (draft.method === 'llm') bindWorkflowModelPicker(draft, selected, disabled, updateFormatStep);
    else updateFormatStep(false);
    const picker = $('#workflow-languages');
    if (picker) {
        textWorkbench.ocrStatus ||= api('ocr').catch(error => {
            textWorkbench.ocrStatus = null;
            throw error;
        });
        const selectedLanguages = new Set(draft.languages.split('+').filter(Boolean));
        bindOcrLanguagePicker(picker, selectedLanguages, $('#workflow-ocr-status'), textWorkbench.ocrStatus, {
            disabled,
            onChange(languages) {
                const value = [...languages].join('+');
                if (!value || value.length > 160) {
                    toast(t(value ? 'Choose fewer OCR languages.' : 'Choose at least one OCR language.'));
                    return false;
                }
                draft.languages = value;
                saveWorkflowDraft(selected, draft);
            },
        });
    }
    $('#start-workflow')?.addEventListener('click', () => startTextWorkflow(selected));
    $('#stop-workflow')?.addEventListener('click', event => stopTextWorkflow(selected, event.currentTarget));
    renderTextOutput(selected);
}

function renderTextOutput(workflow) {
    let details = '';
    if (workflow?.status === 'running') {
        details = `<p>${t('{0} of {1} files processed', workflow.files_done, workflow.file_count)}</p>` +
            (workflow.page_count
                ? `<progress max="${workflow.page_count}" value="${workflow.pages_done}"></progress><p>${t('{0} of {1} pages processed', workflow.pages_done, workflow.page_count)}</p>`
                : `<progress></progress><p>${t('Preparing document…')}</p>`);
    }
    if (workflow?.status === 'stopping') details = `<progress></progress><p>${t('Stopping…')}</p>`;
    if (workflow?.status === 'stopped') details = `<p>${t('Extraction stopped.')}</p>`;
    if (workflow?.status === 'error') {
        details = `<p class="error-message workflow-batch-errors">${esc((workflow.error || 'The workflow failed.').split('\n').map(processingWarning).join('\n'))}</p>`;
    }
    const exports = textWorkbench.exports;
    const validExports = new Set(exports.map(file => file.id));
    for (const id of textWorkbench.selectedExports) {
        if (!validExports.has(id)) textWorkbench.selectedExports.delete(id);
    }
    const dates = new Intl.DateTimeFormat(document.documentElement.lang, {dateStyle: 'medium', timeStyle: 'medium'});
    const history = exports.map(file => `<article class="workflow-download">
        <label class="workflow-export-choice"><input type="checkbox" class="doc-checkbox" data-select-export="${esc(file.id)}">
            <strong>${esc(file.name)}</strong></label>
        <time class="doc-meta" datetime="${new Date(file.created * 1000).toISOString()}">${esc(dates.format(file.created * 1000))}</time>
    </article>`).join('');
    for (const target of [$('#workflow-output'), $('#workflow-inline-output')]) {
        if (!target.firstElementChild) {
            target.innerHTML = '<div class="workflow-output-status" role="status"></div><div class="workflow-history"></div><div class="workflow-export-actions"></div>';
            target.addEventListener('change', event => {
                const input = event.target;
                if ('selectExport' in input.dataset) {
                    if (input.checked) textWorkbench.selectedExports.add(input.dataset.selectExport);
                    else textWorkbench.selectedExports.delete(input.dataset.selectExport);
                } else if ('selectAllExports' in input.dataset) {
                    textWorkbench.selectedExports = new Set(input.checked ? textWorkbench.exports.map(file => file.id) : []);
                } else return;
                updateExportSelection();
            });
            target.addEventListener('click', event => {
                if (event.target.closest('[data-download-selected]')) downloadTextExports();
                if (event.target.closest('[data-import-selected]')) importTextExports();
                const trigger = event.target.closest('[data-delete-selected]');
                if (trigger) confirmDeleteTextExports(trigger);
            });
        }
        const [status, list, actions] = target.children;
        if (status.dataset.markup !== details) {
            status.dataset.markup = details;
            status.innerHTML = details;
        }
        const html = history || (!details && target.id === 'workflow-output' ? `<p>${t('Your converted file will appear here.')}</p>` : '');
        if (list.dataset.markup !== html) {
            list.dataset.markup = html;
            list.innerHTML = html;
        }
        const controls = exports.length ? `<label class="workflow-export-choice">
            <input type="checkbox" class="doc-checkbox" data-select-all-exports aria-label="${t('Select all exports')}">
            <span data-export-count></span></label>
            <button type="button" class="button" data-download-selected>${icon('download')}${t('Download selected')}</button>
            <button type="button" class="button" data-import-selected>${t('Add selected to AI workspace')}</button>
            <button type="button" class="button" data-delete-selected aria-haspopup="dialog">${t('Delete')}</button>
            <div class="workflow-delete-popup" popover role="dialog" aria-labelledby="${target.id}-delete-message">
                <p id="${target.id}-delete-message"></p>
                <div>
                    <button type="button" class="button" data-delete-cancel autofocus>${t('Cancel')}</button>
                    <button type="button" class="button" data-delete-confirm>${t('Delete')}</button>
                </div>
            </div>` : '';
        if (actions.dataset.markup !== controls) {
            actions.dataset.markup = controls;
            actions.innerHTML = controls;
        }
        target.classList.toggle('has-workflow-output', Boolean(details || history));
    }
    updateExportSelection();
}

function updateExportSelection() {
    const ids = textWorkbench.exports.filter(file => textWorkbench.selectedExports.has(file.id)).map(file => file.id);
    $$('[data-select-export]').forEach(input => {input.checked = textWorkbench.selectedExports.has(input.dataset.selectExport);});
    $$('[data-select-all-exports]').forEach(input => {
        input.checked = !!ids.length && ids.length === textWorkbench.exports.length;
        input.indeterminate = !!ids.length && !input.checked;
    });
    $$('[data-export-count]').forEach(node => {node.textContent = t('{0} selected', ids.length);});
    $$('[data-download-selected], [data-import-selected], [data-delete-selected]').forEach(button => {button.disabled = !ids.length;});
}

function confirmDeleteTextExports(trigger) {
    const workspaceId = state.workspaceId;
    const ids = textWorkbench.exports.filter(file => textWorkbench.selectedExports.has(file.id)).map(file => file.id);
    if (!ids.length) return;
    const popup = trigger.nextElementSibling;
    popup.querySelector('p').textContent = ids.length === 1
        ? t('Delete the selected output file?')
        : t('Delete {0} selected output files?', ids.length);
    const close = () => {
        popup.hidePopover();
        trigger.focus();
    };
    popup.querySelector('[data-delete-cancel]').onclick = close;
    popup.querySelector('[data-delete-confirm]').onclick = () => {
        close();
        deleteTextExports(workspaceId, ids);
    };
    const anchor = trigger.getBoundingClientRect();
    popup.style.width = `${Math.min(anchor.width, 290)}px`;
    popup.style.left = `${anchor.right - parseFloat(popup.style.width)}px`;
    popup.style.top = '0';
    popup.showPopover({source: trigger});
    popup.style.top = `${Math.max(8, anchor.top - popup.offsetHeight - 8)}px`;
}

async function deleteTextExports(workspaceId, ids) {
    try {
        await api('text-workflows/delete-exports', {workspace_id: workspaceId, export_ids: ids});
        if (state.workspaceId === workspaceId) await refreshTextWorkspace();
    } catch (error) {
        toast(error.message);
    }
}

function downloadTextExports() {
    const query = textWorkspaceQuery();
    for (const file of textWorkbench.exports) {
        if (!textWorkbench.selectedExports.has(file.id)) continue;
        const link = document.createElement('a');
        link.href = '/api/text-workflows/download/' + encodeURIComponent(file.id) + query;
        link.download = file.name;
        document.body.append(link);
        link.click();
        link.remove();
    }
}

async function importTextExports() {
    const files = textWorkbench.exports.filter(file => textWorkbench.selectedExports.has(file.id));
    const sourceWorkspace = state.workspaceId;
    if (!files.length) return;
    let workspaces;
    try {
        workspaces = await api('workspaces');
    } catch (error) {
        toast(error.message);
        return;
    }
    if (!textModeActive() || state.workspaceId !== sourceWorkspace) return;
    modal(t('Add selected to AI workspace'), `<p>${textFileCount(files.length)}</p>
        <label class="form-field">${t('Choose workspace')}<select id="workflow-import-workspace">
            ${workspaces.map(workspace => `<option value="${esc(workspace.id)}" ${workspace.id === sourceWorkspace ? 'selected' : ''}>
                ${esc(workspaceName(workspace))}</option>`).join('')}
        </select></label>
        <div id="workflow-import-status" class="workflow-batch-errors" role="status"></div>
        <div class="modal-actions"><button type="button" class="button" id="workflow-import-cancel">${t('Cancel')}</button>
            <button type="button" class="button dark" id="workflow-import-add" ${workspaces.length ? '' : 'disabled'}>${t('Add')}</button>
        </div>`);
    const picker = $('#workflow-import-workspace'), status = $('#workflow-import-status');
    $('#workflow-import-cancel').onclick = () => $('#modal').close();
    $('#workflow-import-add').onclick = async event => {
        const button = event.currentTarget;
        const destination = picker.value;
        const name = workspaceName(workspaces.find(workspace => workspace.id === destination));
        button.disabled = picker.disabled = true;
        status.textContent = t('Adding files…');
        try {
            const {upload_id: uploadId} = await api('text-workflows/import-selected', {
                workspace_id: sourceWorkspace, target_workspace_id: destination, export_ids: files.map(file => file.id),
            });
            let job;
            do {
                await new Promise(resolve => setTimeout(resolve, 700));
                job = await api('uploads/' + encodeURIComponent(uploadId) + textWorkspaceQuery(destination));
                if (status.isConnected) status.textContent = uploadProgress(job.detail);
            } while (job.status === 'running');
            if (state.workspaceId === destination) await refreshItems('documents', destination);
            if (job.status === 'error') {
                if (status.isConnected) status.textContent = diagnosticText(job.error);
                else toast(job.error);
                return;
            }
            if (button.isConnected) $('#modal').close();
            toast(t('Added to {0}.', name));
        } catch (error) {
            if (status.isConnected) status.textContent = error.message;
            else toast(error.message);
            button.disabled = picker.disabled = false;
        }
    };
}

function chooseTextSource() {
    if (!state.workspaceId) { createWorkspace(); return; }
    $('#workflow-file').click();
}

async function uploadTextSource(files) {
    const queuedFiles = [...files];
    const wid = state.workspaceId;
    if (!wid) { createWorkspace(); return; }
    if (!queuedFiles.length || textWorkbench.uploading === wid) return;
    textWorkbench.uploading = wid;
    renderTextWorkbench();
    try {
        for (const file of queuedFiles) {
            if (file.size > 25 * 1024 * 1024) { toast(t('{0}: maximum size is 25 MB.', file.name)); continue; }
            try {
                await api('text-sources', {workspace_id: wid, name: file.name, data: await readBase64(file)});
            } catch (error) {
                toast(file.name + ': ' + error.message);
            }
        }
        if (state.workspaceId === wid) await refreshTextWorkspace();
    } catch (error) { toast(error.message); }
    finally {
        if (textWorkbench.uploading === wid) textWorkbench.uploading = null;
        renderTextWorkbench();
    }
}

function removeTextSource(sourceId) {
    const wid = state.workspaceId;
    modal(t('Remove source'), `<p>${t('Existing workflow downloads will stay available.')}</p>
        <div class="modal-actions"><button class="button" id="confirm-remove-text-source">${t('Remove source')}</button></div>`);
    $('#confirm-remove-text-source').onclick = async event => {
        event.target.disabled = true;
        try {
            await api('text-sources/remove', {workspace_id: wid, source_id: sourceId});
            $('#modal').close();
            if (state.workspaceId === wid) await refreshTextWorkspace();
        } catch (error) { toast(error.message); event.target.disabled = false; }
    };
}

async function createTextWorkflow() {
    const wid = state.workspaceId, sourceIds = [...textWorkbench.selectedSources];
    if (!sourceIds.length) return;
    $('#new-workflow').disabled = true;
    if ($('#workflow-empty-action')) $('#workflow-empty-action').disabled = true;
    try {
        const {id} = await api('text-workflows', {workspace_id: wid, source_ids: sourceIds});
        if (wid !== state.workspaceId) return;
        selectTextWorkflow(id);
        await refreshTextWorkspace();
        $('#workflow-flow [data-choice]')?.focus();
    } catch (error) { toast(error.message); renderTextWorkbench(); }
}

function editTextWorkflow(id) {
    const workflow = textWorkbench.workflows.find(item => item.id === id);
    const wid = state.workspaceId;
    if (!workflow) return;
    modal(t('Manage workflow'), `<label class="form-field">${t('Workflow name')}<input id="workflow-title-edit" maxlength="120" value="${esc(workflow.title === 'New workflow' ? t(workflow.title) : workflow.title)}"></label>
        <div class="modal-actions"><button class="button" id="workflow-delete" ${textWorkflowRunning(workflow) ? 'disabled' : ''}>${t('Delete workflow')}</button>
        <button class="button dark" id="workflow-rename">${t('Save')}</button></div>`);
    const save = async (action, title) => {
        try {
            await api('text-workflows/' + action, {workspace_id: wid, id, title});
            $('#modal').close();
            if (action === 'delete') {
                textWorkbench.drafts.delete(id);
                localStorage.removeItem('workflow-draft:' + id);
            }
            if (wid === state.workspaceId) await refreshTextWorkspace();
        } catch (error) { toast(error.message); }
    };
    $('#workflow-rename').onclick = () => save('rename', $('#workflow-title-edit').value);
    $('#workflow-title-edit').onkeydown = event => { if (event.key === 'Enter') $('#workflow-rename').click(); };
    $('#workflow-delete').onclick = () => {
        modal(t('Delete workflow'), `<p>${t('Delete this workflow and all of its output files?')}</p>
            <div class="modal-actions"><button class="button" id="confirm-delete-workflow">${t('Delete workflow')}</button></div>`);
        $('#confirm-delete-workflow').onclick = () => save('delete');
    };
}

async function startTextWorkflow(workflow, request, targets) {
    const wid = state.workspaceId;
    if (textWorkbench.starting || textWorkflowRunning(workflow) || (request && request.workspace_id !== wid)) return;
    const body = request || {
        workspace_id: wid, id: workflow.id, ...workflowDraft(workflow),
        source_ids: [...textWorkbench.selectedSources],
    };
    if (!body.source_ids.length) {
        toast(t('Select source files to run this workflow.'));
        return;
    }
    if (body.method === 'llm' && !body.model.trim()) {
        toast(t('Choose a provider and enter an image-capable model.'));
        $('#workflow-model')?.focus();
        return;
    }
    textWorkbench.starting = workflow.id;
    renderTextWorkbench();
    try {
        await api('text-workflows/run', {...body, confirmed_remote_targets: targets});
        if (wid === state.workspaceId && textModeActive()) {
            if (window.innerWidth > 900) panelLayout.setEvidenceOpen(true);
            await refreshTextWorkspace();
        }
    } catch (error) {
        if (error.remoteTargets && wid === state.workspaceId && textModeActive()) {
            modal(t('Send document pages to a remote provider?'), `<p>${t('This workflow sends page images to the selected provider.')}</p>
                ${error.remoteTargets.map(target => `<p><strong>${esc(target.name)} · ${esc(target.model)}</strong><br>${esc(target.endpoint)}</p>`).join('')}
                <div class="modal-actions"><button class="button dark" id="confirm-workflow-cloud">${t('Send pages and start')}</button></div>`);
            $('#confirm-workflow-cloud').onclick = () => {
                $('#modal').close();
                startTextWorkflow(workflow, body, error.remoteTargets);
            };
        } else { toast(error.message); }
    } finally {
        if (textWorkbench.starting === workflow.id) textWorkbench.starting = null;
        renderTextWorkbench();
    }
}

async function stopTextWorkflow(workflow, button) {
    const wid = state.workspaceId;
    button.disabled = true;
    button.textContent = t('Stopping…');
    try {
        await api('text-workflows/stop', {workspace_id: wid, id: workflow.id});
        if (state.workspaceId === wid && textModeActive()) await refreshTextWorkspace();
    } catch (error) {
        button.disabled = false;
        button.textContent = t('Stop extraction');
        toast(error.message);
    }
}

function textWorkflowHelp() {
    modal(t('Text Extraction'), `<p>${t('Select source documents, create a workflow, and choose a processing method and output format.')}</p>
        <p>${t('Classic OCR uses native PDF text where available and runs Tesseract locally on scanned pages. LLM transcription sends page images to the chosen image-capable model.')}</p>
        <p>${t('PDF output keeps the page appearance and adds searchable text. Word, Markdown and text exports contain the transcription.')}</p>`);
}

function initTextWorkflows() {
    $$('[data-app-mode]').forEach(button => button.onclick = () => setAppMode(button.dataset.appMode));
    $('#new-workflow').onclick = createTextWorkflow;
    $('#workflow-upload').onclick = chooseTextSource;
    $('#workflow-file').onchange = async event => { await uploadTextSource(event.target.files); event.target.value = ''; };
    $('#workflow-upload').ondragover = event => { event.preventDefault(); event.currentTarget.classList.add('dragging'); };
    $('#workflow-upload').ondragleave = event => event.currentTarget.classList.remove('dragging');
    $('#workflow-upload').ondrop = event => {
        event.preventDefault();
        event.currentTarget.classList.remove('dragging');
        uploadTextSource(event.dataTransfer.files);
    };
    document.addEventListener('app-language-change', renderTextWorkbench);
    setAppMode(textWorkbench.mode);
}
