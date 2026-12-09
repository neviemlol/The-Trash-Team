import {renderMap} from './maps.js';
import {requestData} from './api-client.js';

const $=s=>document.querySelector(s);
const labels={ready:'Pickup ready',monitoring:'Monitoring',stale:'Stale reading',missing:'No reading',assigned:'In collection',collected:'Collected'};
const state={data:null,selected:new Set(),view:'overview',query:'',filter:'all',busy:false,online:false};
// Planning collections is for collector accounts; the server enforces this too.
const canAct=()=>state.online&&state.data?.canDispatch===true;
const collectorOnly='Only collector accounts can plan collections.';
const esc=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const relative=iso=>{if(!iso)return 'No reading yet';const m=Math.max(0,Math.floor((Date.now()-Date.parse(iso))/60000));return m<1?'Just now':m<60?`${m} min ago`:m<1440?`${Math.floor(m/60)} hr ago`:`${Math.floor(m/1440)} day${m>=2880?'s':''} ago`;};
const absolute=iso=>iso?new Date(iso).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'}):'Never received';
function currentStatus(b){if(!b.observedAt||b.fill===null)return 'missing';if(Date.now()-Date.parse(b.observedAt)>state.data.staleAfterMinutes*60000)return 'stale';return b.collection==='assigned'?'assigned':b.collection==='collected'?'collected':b.fill>=state.data.threshold?'ready':'monitoring';}
const badge=b=>`<span class="badge ${b.status}">${labels[b.status]}</span>`;
const viewCopy = {
  overview: ['A cleaner neighborhood, in view.', 'Know what needs collecting. Keep the rest moving.'],
  directory: ['Every bin. One clear view.', 'Explore the pilot inventory and inspect the latest known reading.'],
  queue: ['Collect where it counts.', 'Select fresh, pickup-ready bins and assign a demo crew.'],
  health: ['Keep the signals reliable.', 'Investigate missing and stale readings before making collection decisions.']
};

function navigate(view, filter = 'all') {
  if (!Object.hasOwn(viewCopy, view)) return;
  state.view = view;
  state.filter = filter;
  state.query = '';
  $('#status-filter').value = filter;
  $('#search').value = '';
  document.querySelectorAll('.nav[data-view]').forEach(button => {
    const active = button.dataset.view === view;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  $('#page-title').textContent = viewCopy[view][0];
  $('#page-subtitle').textContent = viewCopy[view][1];
  render();
}

function renderViewPanel() {
  const panel = $('#view-panel');
  panel.hidden = !['queue', 'health'].includes(state.view);
  if (panel.hidden) return;
  if (state.view === 'queue') {
    const ready = state.data.bins.filter(bin => bin.status === 'ready');
    panel.innerHTML = `
      <h2 id="view-panel-heading">Plan a collection</h2>
      <p>${ready.length} bin${ready.length === 1 ? '' : 's'} ready for pickup. ${state.data.canDispatch ? 'Select individual bins below or review all eligible bins together. Open a dispatch to review its crew and collection progress.' : collectorOnly + ' You can follow bins and dispatches here.'}</p>
      <div class="view-actions">
        <button class="button primary" data-select-ready ${!ready.length || !canAct() ? 'disabled' : ''}>Review pickup-ready bins</button>
        <button class="button secondary" data-review-selection ${!state.selected.size || !canAct() ? 'disabled' : ''}>Review selection (${state.selected.size})</button>
        <button class="button secondary" data-view="directory" data-filter="assigned">View bins in collection</button>
      </div>`;
    return;
  }
  const stale = state.data.bins.filter(bin => bin.status === 'stale').length;
  const missing = state.data.bins.filter(bin => bin.status === 'missing').length;
  panel.innerHTML = `
    <h2 id="view-panel-heading">Inspect sensor readings</h2>
    <p>${stale} stale reading${stale === 1 ? '' : 's'} and ${missing} bin${missing === 1 ? '' : 's'} without a reading. Open a bin below for its timestamp, identity and recommended checks.</p>
    <div class="view-actions">
      <button class="button secondary" data-health-filter="all" aria-pressed="${state.filter === 'all'}">All issues (${stale + missing})</button>
      <button class="button secondary" data-health-filter="stale" aria-pressed="${state.filter === 'stale'}">Stale readings (${stale})</button>
      <button class="button secondary" data-health-filter="missing" aria-pressed="${state.filter === 'missing'}">Missing readings (${missing})</button>
    </div>`;
}

function selectReadyBins() {
  if (!state.data || !canAct()) return;
  render();
  state.data.bins.filter(bin => bin.status === 'ready').forEach(bin => state.selected.add(bin.id));
  render();
  openDispatch();
}

function showDispatch(id) {
  const dispatch = state.data?.dispatches.find(item => item.id === id);
  if (!dispatch) return;
  const bins = dispatch.binIds.map(binId => state.data.bins.find(bin => bin.id === binId)).filter(Boolean);
  $('#completion-error').textContent = '';
  $('#dispatch-detail-content').innerHTML = `
    <p class="eyebrow">${esc(dispatch.id)}</p>
    <h2 id="dispatch-detail-title">${esc(dispatch.crew)}</h2>
    <span class="badge ${dispatch.status === 'assigned' ? 'assigned' : 'collected'}">${dispatch.status === 'assigned' ? 'In collection' : 'Completed'}</span>
    <p class="muted">Assigned ${esc(absolute(dispatch.createdAt))}</p>
    ${dispatch.completedAt ? `<p class="muted">Completed ${esc(absolute(dispatch.completedAt))}</p>` : ''}
    <ul class="dialog-bin-list">${bins.map(bin => `<li><button class="bin-name" data-dispatch-bin="${bin.id}">${esc(bin.location)}</button><small>${bin.id} · ${bin.fill === null ? 'No reading' : bin.fill + '% last known fill'}</small></li>`).join('')}</ul>
    ${dispatch.status === 'assigned' ? `
      <p class="dispatch-review-note">Confirm collection after the crew has emptied these ${bins.length === 1 ? 'bin' : 'bins'}. The last sensor value stays visible until a newer reading arrives.</p>
      ${state.data.canDispatch ? `<button class="button primary wide completion-action" data-confirm-complete="${esc(id)}" ${!canAct() ? 'disabled' : ''}>Confirm demo collection</button>` : `<p class="dispatch-review-note">${collectorOnly}</p>`}` : '<p class="dispatch-review-note">Collection has been recorded for these bins.</p>'}`;
  $('#dispatch-detail-dialog').showModal();
}

async function completeDispatch(button) {
  if (!canAct() || button.disabled) return;
  button.disabled = true;
  $('#completion-error').textContent = '';
  try {
    accept(await request(`/api/dispatches/${button.dataset.confirmComplete}/complete`, {}));
    $('#dispatch-detail-dialog').close();
    toast('Demo collection recorded. Sensor fill values have been preserved.');
  } catch (error) {
    $('#completion-error').textContent = error.message;
    button.disabled = false;
  }
}
function toast(message){$('#toast').textContent=message;$('#toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('#toast').hidden=true,4500);}
async function request(path,body){return requestData(path,body,state.data?.csrfToken);}
function accept(data){state.data=data;state.online=true;showAccount(data.user);$('#error').hidden=true;document.body.classList.remove('error-mode');$('#loading').hidden=true;$('#dashboard').hidden=false;$('#crew').replaceChildren(...data.crews.map(c=>new Option(c,c)));render();}
async function load(announce=false){if(state.busy)return;state.busy=true;$('#refresh').disabled=true;try{accept(await request('/api/bootstrap'));$('#fetched-at').textContent='Workspace refreshed '+new Date().toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'});if(announce)toast('Workspace refreshed. Original reading timestamps retained.');}catch(error){state.online=false;$('#loading').hidden=true;$('#error').hidden=false;$('#error').textContent=`Could not reach the local backend. ${error.message} Use Refresh readings to retry. ${state.data?'Previously loaded data is shown; collection actions are disabled.':''}`;document.body.classList.add('error-mode');render();$('#selection-bar').hidden=true;}finally{state.busy=false;$('#refresh').disabled=false;}}
function filteredBins(){return state.data.bins.filter(b=>{
  const viewMatch=state.view==='queue'?b.status==='ready':state.view==='health'?['stale','missing'].includes(b.status):true;
  const filterMatch=state.filter==='all'||(state.filter==='attention'?['stale','missing'].includes(b.status):b.status===state.filter);
  return viewMatch&&filterMatch&&`${b.id} ${b.location} ${b.wasteType}`.toLowerCase().includes(state.query.toLowerCase());
});}
function render(){if(!state.data)return;for(const b of state.data.bins)b.status=currentStatus(b);for(const id of state.selected)if(!state.data.bins.some(b=>b.id===id&&b.status==='ready'))state.selected.delete(id);
  const bins=state.data.bins,ready=bins.filter(b=>b.status==='ready').sort((a,b)=>b.fill-a.fill),attention=bins.filter(b=>['stale','missing'].includes(b.status));
  const metrics=[[bins.length,'Bins in pilot','Rachelsmolen · Eindhoven','▦'],[ready.length,'Ready for pickup','At or above 80% full','↗'],[attention.length,'Need attention',`${bins.filter(b=>b.status==='stale').length} stale · ${bins.filter(b=>b.status==='missing').length} no reading`,'⌁'],[bins.filter(b=>b.collection==='assigned').length,'In collection','Demo crew assignment','→']];
  const metricViews = [['directory', 'all'], ['queue', 'all'], ['health', 'all'], ['directory', 'assigned']];
  $('#metrics').innerHTML=metrics.map(([value,label,caption,icon], index)=>`<button class="metric metric-button" data-view="${metricViews[index][0]}" data-filter="${metricViews[index][1]}" aria-label="${label}: ${value}. Open ${label.toLowerCase()}."><span class="metric-label">${label}</span><span class="metric-value" style="display:block">${value}<span aria-hidden="true">${icon}</span></span><span class="metric-caption">${caption}</span></button>`).join('');
  renderMap(bins,showDetail);$('#queue-count').textContent=ready.length;
  $('#pickup-list').innerHTML=ready.slice(0,3).map(b=>`<button class="pickup-item" data-detail="${b.id}"><span><strong>${esc(b.location)}</strong><small>${b.id} · ${relative(b.observedAt)}</small></span><b>${b.fill}%</b></button>`).join('')||'<p class="empty">No pickup-ready bins.<br>Fresh readings above 80% appear here.</p>';
  $('#select-ready').disabled=!ready.length||!canAct();$('#select-ready-caption').textContent=state.data.canDispatch?'Creates a local demo dispatch. No crew is notified.':collectorOnly;
  const visible=filteredBins();$('#bin-rows').innerHTML=visible.map(b=>`<tr><td class="check-cell"><input type="checkbox" aria-label="Select ${b.id} for dispatch" data-select="${b.id}" ${state.selected.has(b.id)?'checked':''} ${b.status!=='ready'||!canAct()?'disabled':''} title="${!state.data.canDispatch?collectorOnly:b.status==='ready'?'Select for demo dispatch':'Only fresh, pickup-ready bins can be selected'}"></td><td><button class="bin-name" data-detail="${b.id}">${esc(b.location)}</button><span class="bin-id">${b.id} · ${esc(b.wasteType)}</span></td><td class="fill-cell"><div class="fill-top"><strong>${b.fill===null?'—':b.fill+'%'}</strong></div><div class="fill-track ${b.status}" aria-hidden="true"><span style="width:${b.fill||0}%"></span></div></td><td class="reading" title="${esc(absolute(b.observedAt))}">${relative(b.observedAt)}<small>${b.status==='stale'?'Last known value · not current':b.status==='collected'?'Pre-collection reading':b.source==='demo'?'Demo sensor reading':b.source==='sensor'?'Live sensor reading':'Sensor test reading'}</small></td><td>${badge(b)}</td><td><button class="details-link" data-detail="${b.id}" aria-label="View ${b.id} details">↗</button></td></tr>`).join('')||'<tr><td colspan="6" class="empty">No bins match this view. Try another search or status.</td></tr>';
  $('#result-count').textContent=`Showing ${visible.length} of ${bins.length} bins`;
  $('#overview-grid').hidden=state.view!=='overview';$('#dispatch-section').hidden=!['overview','queue'].includes(state.view);
  $('#directory-heading').textContent=state.view==='queue'?'Pickup-ready bins':state.view==='health'?'Readings needing attention':'Bin directory';
  $('#directory-eyebrow').textContent=state.view==='health'?'Inspect before dispatching':'Your neighborhood · demo inventory';
  $('#dispatch-list').innerHTML=[...state.data.dispatches].reverse().map(d=>`<div class="dispatch-row"><div class="dispatch-info"><strong>${esc(d.crew)} · ${d.binIds.length} bin${d.binIds.length===1?'':'s'}</strong><small>${esc(d.id)} · ${esc(d.binIds.join(', '))}</small><small>${d.status==='completed'?'Completed':'Assigned'} ${esc(absolute(d.completedAt||d.createdAt))}</small></div><span class="badge ${d.status==='assigned'?'assigned':'collected'}">${d.status==='assigned'?'In collection':'Completed'}</span><button class="button secondary" data-dispatch="${esc(d.id)}">View dispatch</button>${d.status==='assigned'&&state.data.canDispatch?`<button class="button secondary" data-complete="${esc(d.id)}">Mark demo collected</button>`:''}</div>`).join('')||'<p class="empty">No demo dispatches yet.</p>';
  renderViewPanel();
  selectionBar();
}
function selectionBar(){
  $('#selected-count').textContent=state.selected.size;
  $('#selection-bar').hidden=!state.selected.size||!canAct();
  const review = document.querySelector('[data-review-selection]');
  if (review) {
    review.textContent = `Review selection (${state.selected.size})`;
    review.disabled = !state.selected.size || !canAct();
  }
}
function showDetail(id){const b=state.data?.bins.find(b=>b.id===id);if(!b)return;b.status=currentStatus(b);$('#detail-content').innerHTML=`<p class="eyebrow">${b.id} · ${b.source==='sensor'?'Live sensor bin':'Demo bin'}</p><h2 id="detail-title">${esc(b.location)}</h2>${badge(b)}<dl class="detail-grid"><div><dt>Last known fill</dt><dd>${b.fill===null?'No reading':b.fill+'%'}</dd></div><div><dt>Waste stream</dt><dd>${esc(b.wasteType)}</dd></div><div><dt>Reading received</dt><dd>${esc(absolute(b.observedAt))}</dd></div><div><dt>Collection state</dt><dd>${esc(b.collection==='none'?'Unassigned':b.collection)}</dd></div><div><dt>${b.source==='sensor'?'Coordinates':'Illustrative coordinates'}</dt><dd>${b.lat.toFixed(5)}, ${b.lng.toFixed(5)}</dd></div><div><dt>Source</dt><dd>${b.source==='demo'?'Demo fixture':b.source==='sensor'?'Live sensor':'Sensor test'}</dd></div></dl><p class="detail-note">${b.status==='stale'?'This reading is older than 30 minutes. Check the sensor before dispatching.':b.status==='missing'?(b.sensorError?'The sensor reported an error (-1) instead of a fill level. Check the bin\'s sensor.':'No valid reading has arrived for this bin. Inspect the sensor and bin identity.'):b.collection==='collected'?'Demo collection recorded. Fill level remains the last sensor value until a newer reading arrives.':b.source==='sensor'?'Live readings from the physical bin. Collection dispatches are still demo-only.':'Demo bin: location and reading are illustrative. No physical bin or crew is connected.'}</p>${b.status==='ready'&&state.data.canDispatch?`<div class="detail-actions"><button class="button primary wide" id="detail-select" ${!canAct()?'disabled':''}>${state.selected.has(id)?'Remove from selection':'Select for demo dispatch'}</button></div>`:''}`;
  const action=$('#detail-select');if(action)action.onclick=()=>{state.selected.has(id)?state.selected.delete(id):state.selected.add(id);$('#detail-dialog').close();render();};$('#detail-dialog').showModal();
}
function openDispatch(){
  if(!state.data || !canAct())return;
  render();
  if(!state.selected.size){toast('Choose a fresh, pickup-ready bin to create a dispatch.');return;}
  $('#dispatch-error').textContent='';
  $('#dispatch-summary').textContent=[...state.selected].map(id=>{const b=state.data.bins.find(b=>b.id===id);return `${id} · ${b.location} (${b.fill}%)`;}).join(' / ');
  $('#dispatch-dialog').showModal();
}
$('#refresh').onclick=()=>load(true);
function showAccount(user) {
  if (!user) return;
  const role = user.role === 'collector' ? 'Collector' : 'Resident';
  $('#workspace-label').textContent = `${role} workspace`;
  $('#account-name').textContent = `${user.firstName} ${user.lastName}`;
  $('#session-state').textContent = `${role} account`;
  $('#session-state').hidden = false;
}

$('#sign-out').onclick = async () => {
  const button = $('#sign-out');
  button.disabled = true;
  try {
    await fetch('/api/auth/logout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Binwise-Token': state.data?.csrfToken || '' },
      body: '{}',
      credentials: 'same-origin'
    });
  } finally {
    window.location.replace('/login');
  }
};
$('#search').oninput=e=>{state.query=e.target.value;render();};$('#status-filter').onchange=e=>{state.filter=e.target.value;render();};
document.addEventListener('click', e => {
  const navigation = e.target.closest('[data-view]');
  if (navigation) navigate(navigation.dataset.view, navigation.dataset.filter || 'all');

  const detail = e.target.closest('[data-detail]');
  if (detail) showDetail(detail.dataset.detail);

  const health = e.target.closest('[data-health-filter]');
  if (health) navigate('health', health.dataset.healthFilter);

  if (e.target.closest('[data-select-ready]')) selectReadyBins();
  if (e.target.closest('[data-review-selection]')) openDispatch();

  const dispatch = e.target.closest('[data-dispatch], [data-complete]');
  if (dispatch) showDispatch(dispatch.dataset.dispatch || dispatch.dataset.complete);

  const confirm = e.target.closest('[data-confirm-complete]');
  if (confirm) completeDispatch(confirm);

  const dispatchBin = e.target.closest('[data-dispatch-bin]');
  if (dispatchBin) {
    $('#dispatch-detail-dialog').close();
    showDetail(dispatchBin.dataset.dispatchBin);
  }
});
$('#bin-rows').addEventListener('change',e=>{if(!e.target.matches('[data-select]'))return;const id=e.target.dataset.select;e.target.checked?state.selected.add(id):state.selected.delete(id);selectionBar();});
$('#select-ready').onclick=selectReadyBins;
$('#clear-selection').onclick=()=>{state.selected.clear();render();};$('#open-dispatch').onclick=openDispatch;$('#cancel-dispatch').onclick=()=>$('#dispatch-dialog').close();
$('#dispatch-form').onsubmit=async e=>{e.preventDefault();$('#confirm-dispatch').disabled=true;$('#dispatch-error').textContent='';try{accept(await request('/api/dispatches',{binIds:[...state.selected],crew:$('#crew').value}));state.selected.clear();$('#dispatch-dialog').close();render();toast('Demo dispatch created and saved locally.');}catch(error){$('#dispatch-error').textContent=error.message;}finally{$('#confirm-dispatch').disabled=false;}};
setInterval(()=>{if(state.data&&state.online&&!document.querySelector('dialog[open]'))render();},30000);
load();
