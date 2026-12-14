(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const KEY = 'afrieye-session';
  const BASE = (location.protocol === 'http:' || location.protocol === 'https:') ? location.origin : 'http://127.0.0.1:8000';
  let latestPatientCredential = null;
  let latestStaffCredential = null;
  let accessRequestId = sessionStorage.getItem('afrieye-access-request');
  const COUNTIES = ["Baringo","Bomet","Bungoma","Busia","Elgeyo-Marakwet","Embu","Garissa","Homa Bay","Isiolo","Kajiado","Kakamega","Kericho","Kiambu","Kilifi","Kirinyaga","Kisii","Kisumu","Kitui","Kwale","Laikipia","Lamu","Machakos","Makueni","Mandera","Marsabit","Meru","Migori","Mombasa","Murang'a","Nairobi","Nakuru","Nandi","Narok","Nyamira","Nyandarua","Nyeri","Samburu","Siaya","Taita-Taveta","Tana River","Tharaka-Nithi","Trans Nzoia","Turkana","Uasin Gishu","Vihiga","Wajir","West Pokot"];
  const token = () => sessionStorage.getItem(KEY);
  const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function api(path, options) {
    options = options || {};
    const headers = Object.assign({}, options.headers || {});
    if (token()) headers.Authorization = 'Bearer ' + token();
    if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
    const response = await fetch(BASE + path, Object.assign({}, options, {headers}));
    const data = response.status === 204 ? {} : await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401 && path !== '/auth/login') sessionStorage.removeItem(KEY);
      throw new Error(data.error || 'Request failed (' + response.status + ')');
    }
    return data;
  }
  function notify(text) {
    let node = $('toast');
    if (!node) { node=document.createElement('div');node.id='toast';node.className='toast';document.body.appendChild(node); }
    node.textContent=text;node.classList.remove('hidden');clearTimeout(notify.timer);notify.timer=setTimeout(()=>node.classList.add('hidden'),4500);
  }
  function screens(which) {
    $('setup-screen').classList.toggle('hidden',which!=='setup');
    $('auth-screen').classList.toggle('hidden',which!=='login');
    $('access-screen').classList.toggle('hidden',which!=='access');
    $('password-screen').classList.toggle('hidden',which!=='password');
    $('portal-root').classList.toggle('hidden',which!=='portal');
  }
  function errorAt(id, message) { const node=$(id);node.textContent=message;node.classList.remove('hidden'); }
  $('setup-form').addEventListener('submit',async e=>{
    e.preventDefault();$('setup-error').classList.add('hidden');
    const username=$('setup-user').value,password=$('setup-password').value;
    if(password!==$('setup-confirm').value){errorAt('setup-error','The passwords do not match.');return;}
    try{
      await api('/setup/initial-admin',{method:'POST',body:JSON.stringify({username:username,password:password})});
      const login=await api('/auth/login',{method:'POST',body:JSON.stringify({username:username,password:password})});
      sessionStorage.setItem(KEY,login.token);await load();
    }catch(err){errorAt('setup-error',err.message);}
  });
  document.querySelectorAll('[data-request-role]').forEach(button=>button.addEventListener('click',()=>{
    $('access-role').value=button.dataset.requestRole;
    $('access-role').dispatchEvent(new Event('change'));
    screens('access');
    if(accessRequestId){const message=$('access-message');message.innerHTML='Check the status of your previous request. Reference: <b>'+esc(accessRequestId)+'</b> <button type="button" class="btn secondary" id="check-access-status">Check status</button>';message.className='alert info';$('check-access-status').addEventListener('click',checkAccessStatus);}
  }));
  $('back-to-login').addEventListener('click',()=>screens('login'));
  $('access-role').addEventListener('change',()=>{
    const role=$('access-role').value;
    $('access-county-field').classList.toggle('hidden',role!=='county_official');
    const labels={chw:'CHW / promoter ID reference',doctor:'Professional registration / licence number',county_official:'County staff ID / appointment reference'};
    const placeholders={chw:'Staff or community health promoter ID',doctor:'Professional registration or licence number',county_official:'County staff ID or appointment reference'};
    $('credential-reference-label').textContent=labels[role];$('access-credential-reference').placeholder=placeholders[role];
    $('access-credential-issuer').placeholder=role==='doctor'?'Professional body or registering organization':role==='county_official'?'County government or appointing office':'County, facility, or employer';
  });
  $('access-form').addEventListener('submit',async e=>{
    e.preventDefault();const message=$('access-message');message.className='alert hidden';
    if($('access-password').value!==$('access-confirm').value){message.textContent='The passwords do not match.';message.className='alert warning';return;}
    const form=e.currentTarget,button=form.querySelector('[type=submit]');button.disabled=true;
    try{
      const result=await api('/auth/request-access',{method:'POST',body:JSON.stringify({full_name:$('access-name').value,username:$('access-username').value,work_contact:$('access-contact').value,organization:$('access-organization').value,role:$('access-role').value,county:$('access-role').value==='county_official'?$('access-county').value:'',credential_reference:$('access-credential-reference').value,credential_issuer:$('access-credential-issuer').value,verification_details:$('access-verification').value,password:$('access-password').value})});
      accessRequestId=result.request_id;
      sessionStorage.setItem('afrieye-access-request',accessRequestId);
      message.innerHTML='Request submitted. You cannot sign in until an administrator approves it.<br>Request reference: <b>'+esc(accessRequestId)+'</b> <button type="button" class="btn secondary" id="check-access-status">Check status</button>';
      message.className='alert info';button.textContent='Request submitted';form.querySelectorAll('input,select,textarea').forEach(el=>el.disabled=true);
      $('check-access-status').addEventListener('click',checkAccessStatus);
    }catch(err){message.textContent=err.message;message.className='alert warning';button.disabled=false;}
  });
  async function checkAccessStatus(){
    if(!accessRequestId)return;
    try{const result=await api('/auth/request-status/'+encodeURIComponent(accessRequestId));const message=$('access-message');
      if(result.status==='approved'){message.textContent='Your request is approved. Sign in with '+result.username+' and the password you chose.';message.className='alert info';}
      else if(result.status==='rejected'){message.textContent='Your request was not approved. Contact the facility or county administrator if you need more information.';message.className='alert warning';}
      else{notify('Your request is still awaiting administrator review.');}
    }catch(err){notify(err.message);}
  }
  $('login-form').addEventListener('submit', async e => {
    e.preventDefault();$('login-error').classList.add('hidden');
    try { const result=await api('/auth/login',{method:'POST',body:JSON.stringify({username:$('login-user').value,password:$('login-password').value})});sessionStorage.setItem(KEY,result.token);await load(); }
    catch(err){errorAt('login-error',err.message);}
  });
  $('password-form').addEventListener('submit', async e => {
    e.preventDefault();$('password-error').classList.add('hidden');
    try { await api('/api/password',{method:'POST',body:JSON.stringify({current:$('current-password').value,new:$('new-password').value})});$('password-form').reset();await load(); }
    catch(err){errorAt('password-error',err.message);}
  });
  async function load() {
    try {
      const me=await api('/api/me');
      if(me.must_change_password){screens('password');return;}
      const data=await api('/api/dashboard');
      if(me.role==='admin'){data.users=await api('/api/users');data.accessRequests=await api('/api/access-requests');}
      render(me,data);screens('portal');
    } catch(err) {
      sessionStorage.removeItem(KEY);
      try{const status=await api('/setup/status');screens(status.setup_required?'setup':'login');}
      catch(_){screens('login');}
      if(err.message!=='Sign in to continue.'&&$('auth-screen').classList.contains('hidden'))errorAt('setup-error',err.message);
      else if(err.message!=='Sign in to continue.')errorAt('login-error',err.message);
    }
  }
  function panel(title,hint,body) { return '<section class="panel"><div class="panelhead"><div><h2>'+title+'</h2>'+(hint?'<p class="hint">'+hint+'</p>':'')+'</div></div><div class="panelbody">'+body+'</div></section>'; }
  function stat(label,value,detail) { return '<div class="stat"><span>'+label+'</span><strong>'+value+'</strong><small>'+detail+'</small></div>'; }
  function head(me,title) { return '<header class="top"><div class="crumb">Afrieye / <b>'+esc(title)+'</b></div><div><span class="demo">'+esc(me.role.toUpperCase())+' · '+esc(me.username)+'</span> <button class="btn secondary" id="logout">Sign out</button></div></header>'; }
  function render(me,data) {
    const role=me.role;
    const title=role==='chw'?'Community health worker dashboard':role==='doctor'?'Eye specialist dashboard':role==='patient'?'Patient dashboard':role==='county_official'?'County health dashboard':'Account administration';
    let body=role==='chw'?chw(data):role==='doctor'?doctor(data):role==='patient'?patient(data):role==='county_official'?countyDashboard(data):adminDashboard(data,me);
    $('portal-root').innerHTML=head(me,title)+'<div class="content">'+body+'<p class="privacy" style="margin-top:18px">Prototype only. Model output is not a diagnosis. Clinical decisions belong to qualified eye-care staff. Do not use real patient data with this local development server.</p></div>';
    $('logout').addEventListener('click',async()=>{try{await api('/auth/logout',{method:'POST'});}catch(_){}sessionStorage.removeItem(KEY);$('login-password').value='';screens('login');});
    if(role==='chw')bindChw(data);
    if(role==='doctor')bindDoctor(data);
    if(role==='admin')bindAdmin(data);
  }
  function patientRows(rows) {
    if(!rows.length)return '<div class="empty"><b>No patients yet</b>Create a patient account to start a record.</div>';
    return '<div class="list">'+rows.map(p=>'<div class="item"><div><b>'+esc(p.name)+' · '+esc(p.reference)+'</b><small>'+esc(p.age||'Age not recorded')+' · '+esc(p.area||'')+' '+esc(p.county||'')+'</small></div><span class="badge">Account active</span></div>').join('')+'</div>';
  }
  function screeningRows(rows) {
    if(!rows.length)return '<div class="empty"><b>No screenings yet</b>New cases will appear here.</div>';
    return '<div class="list">'+rows.map(r=>'<div class="item"><div><b>'+esc(r.name)+' · '+esc(r.reference)+'</b><small>'+esc(r.created_at)+' · '+(r.assessment?'Doctor reviewed':'Awaiting doctor review')+(r.doctor_username?' · assigned to '+esc(r.doctor_username):'')+'</small><small>Experimental model output: '+esc(r.prediction)+'</small></div><span class="badge">'+esc(r.referral||'Review pending')+'</span></div>').join('')+'</div>';
  }
  function chw(data) {
    const patients=data.patients||[], rows=data.screenings||[];
    const options=patients.map(p=>'<option value="'+esc(p.id)+'">'+esc(p.name)+' · '+esc(p.reference)+'</option>').join('');
    const credentialHtml=latestPatientCredential?'<div class="alert info"><b>Give the patient this temporary sign-in in person.</b><br>Username: <b>'+esc(latestPatientCredential.username)+'</b><br>Temporary password: <b>'+esc(latestPatientCredential.temporary_password)+'</b><br>They must change it at first sign-in.</div>':'';
    const countyOptions=COUNTIES.map(c=>'<option>'+esc(c)+'</option>').join('');
    const patientForm='<form id="patient-create-form" class="fields"><div class="field"><label>Patient name</label><input id="p-name" required maxlength="80"></div><div class="field"><label>Patient reference ID</label><input id="p-ref" required maxlength="40"></div><div class="field"><label>Age</label><input id="p-age" type="number" min="0" max="120"></div><div class="field"><label>County</label><select id="p-county">'+countyOptions+'</select></div><div class="field"><label>Area / sub-county</label><input id="p-area"></div><div class="field"><label>Diabetes history</label><select id="p-diabetes"><option>Not recorded</option><option>Type 1 diabetes</option><option>Type 2 diabetes</option></select></div><div class="field full"><label>Last eye examination</label><select id="p-exam"><option>Never / unknown</option><option>Within the last 12 months</option><option>More than 12 months ago</option></select></div><div id="credentials" class="field full '+(latestPatientCredential?'':'hidden')+'">'+credentialHtml+'</div><div class="actions field full"><button class="btn primary" type="submit">Create patient account</button></div></form>';
    let screenForm=patients.length?'<form id="screen-form" class="fields"><div class="field full"><label>Patient</label><select id="s-patient" required><option value="">Choose a patient</option>'+options+'</select></div><div class="field full"><label>Assign to eye specialist</label><select id="s-doctor" required><option value="">Loading doctors…</option></select></div><div class="field full"><label>Retinal image (JPG, PNG, WebP; max 10 MB)</label><input id="s-image" type="file" accept="image/jpeg,image/png,image/webp" required></div><div class="field full"><div id="screen-result" class="note hidden"></div></div><div class="actions field full"><button class="btn primary" type="submit">Run model and assign for review</button></div></form>':'<div class="empty"><b>Register a patient first</b>A patient must be in your caseload before screening.</div>';
    return '<div class="head"><div><div class="eyebrow">Community screening</div><h1>Screening workspace</h1><p class="sub">Create patient access, capture retinal images, and assign cases to a doctor.</p></div></div><div class="cards">'+stat('Patients in your caseload',patients.length,'Created by your account')+stat('Screenings recorded',rows.length,'Saved in this workspace')+stat('Awaiting doctor review',rows.filter(r=>!r.assessment).length,'Assigned cases need specialist review')+'</div><div class="grid"><div class="stack">'+panel('Register a patient','CHW-created accounts receive a one-time password.',patientForm)+panel('Submit retinal screening','The image is saved for its assigned doctor.',screenForm)+'</div><div class="stack">'+panel('Recent screenings','Visible to you, the assigned doctor, and the patient.',screeningRows(rows))+panel('Your patients','Patient accounts are limited to their own records.',patientRows(patients))+'</div></div>';
  }
  async function refresh() { const me=await api('/api/me');const data=await api('/api/dashboard');if(me.role==='admin'){data.users=await api('/api/users');data.accessRequests=await api('/api/access-requests');}render(me,data); }
  function bindChw(data) {
    $('patient-create-form').addEventListener('submit',async e=>{
      e.preventDefault();const btn=e.currentTarget.querySelector('[type=submit]');btn.disabled=true;
      try {
        const created=await api('/api/patients',{method:'POST',body:JSON.stringify({name:$('p-name').value,reference:$('p-ref').value,age:$('p-age').value,county:$('p-county').value,area:$('p-area').value,diabetes:$('p-diabetes').value,last_exam:$('p-exam').value})});
        latestPatientCredential=created;e.currentTarget.reset();notify('Patient account created.');await refresh();
      } catch(err){notify(err.message);} finally{btn.disabled=false;}
    });
    const select=$('s-doctor');
    api('/api/doctors').then(list=>{select.innerHTML='<option value="">Choose a doctor</option>'+list.map(d=>'<option value="'+esc(d.username)+'">'+esc(d.username)+'</option>').join('');if(!list.length)select.innerHTML='<option value="">No doctor accounts available</option>';}).catch(err=>{select.innerHTML='<option value="">Could not load doctors</option>';notify(err.message);});
    const form=$('screen-form');if(!form)return;
    form.addEventListener('submit',async e=>{
      e.preventDefault();const btn=form.querySelector('[type=submit]'),file=$('s-image').files[0];if(!file)return;btn.disabled=true;btn.textContent='Running model…';
      try {
        const image=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=()=>reject(new Error('Could not read image.'));reader.readAsDataURL(file);});
        const result=await api('/api/screenings',{method:'POST',body:JSON.stringify({patient_id:$('s-patient').value,doctor:$('s-doctor').value,image:image,image_type:file.type})});
        const box=$('screen-result');box.textContent='Experimental model output: '+result.prediction+'. Sent to the assigned doctor for review.';box.classList.remove('hidden');notify('Screening assigned for clinical review.');await refresh();
      }catch(err){notify(err.message);}finally{btn.disabled=false;btn.textContent='Run model and assign for review';}
    });
  }
  function doctor(data) {
    const rows=data.screenings||[];
    const cases=rows.length?rows.map(r=>'<article class="panel" style="margin-bottom:14px"><div class="panelhead"><div><h2>'+esc(r.name)+' · '+esc(r.reference)+'</h2><p class="hint">'+esc(r.age||'Age not recorded')+' · '+esc(r.area||'')+' '+esc(r.county||'')+' · Submitted '+esc(r.created_at)+'</p></div><span class="badge">'+(r.assessment?'Reviewed':'Review needed')+'</span></div><div class="panelbody"><p class="note">Experimental model output: <b>'+esc(r.prediction)+'</b>. Do not use this output alone to determine care.</p><button class="btn secondary image-button" data-id="'+esc(r.id)+'">View retinal image</button><div id="image-'+esc(r.id)+'" style="margin-top:10px"></div><form class="review-form fields" data-id="'+esc(r.id)+'" style="margin-top:14px"><div class="field full"><label>Clinical assessment</label><textarea name="assessment" required maxlength="2000" placeholder="Enter your clinical review">'+esc(r.assessment||'')+'</textarea></div><div class="field"><label>Follow-up action</label><select name="referral"><option '+(r.referral==='No referral recorded'?'selected':'')+'>No referral recorded</option><option '+(r.referral==='Routine eye-care follow-up'?'selected':'')+'>Routine eye-care follow-up</option><option '+(r.referral==='Urgent eye-care referral'?'selected':'')+'>Urgent eye-care referral</option><option '+(r.referral==='Repeat image required'?'selected':'')+'>Repeat image required</option></select></div><div class="field"><label>Note for patient</label><input name="note" maxlength="1000" value="'+esc(r.clinical_note||'')+'"></div><div class="field full"><button class="btn primary" type="submit">Save clinical review</button></div></form></div></article>').join(''):'<div class="empty"><b>No assigned cases</b>Cases assigned by community health workers will appear here.</div>';
    return '<div class="head"><div><div class="eyebrow">Eye-care review</div><h1>Assigned screening cases</h1><p class="sub">Review the image and record your own assessment and next step.</p></div></div><div class="cards">'+stat('Assigned cases',rows.length,'Only cases assigned to your account')+stat('Awaiting review',rows.filter(r=>!r.assessment).length,'Clinical assessment required')+stat('Reviewed',rows.filter(r=>r.assessment).length,'Your documented review')+'</div>'+cases;
  }
  function bindDoctor(data) {
    document.querySelectorAll('.image-button').forEach(button=>button.addEventListener('click',async()=>{
      button.disabled=true;try{const response=await fetch(BASE+'/api/screenings/'+encodeURIComponent(button.dataset.id)+'/image',{headers:{Authorization:'Bearer '+token()}});if(!response.ok)throw new Error('Could not load assigned image.');const url=URL.createObjectURL(await response.blob());$('image-'+button.dataset.id).innerHTML='<img src="'+url+'" alt="Retinal screening" style="max-width:100%;max-height:420px;border:1px solid var(--line);border-radius:8px">';}catch(err){notify(err.message);}finally{button.disabled=false;}
    }));
    document.querySelectorAll('.review-form').forEach(form=>form.addEventListener('submit',async e=>{
      e.preventDefault();const fields=new FormData(form),btn=form.querySelector('[type=submit]');btn.disabled=true;
      try{await api('/api/screenings/'+encodeURIComponent(form.dataset.id)+'/review',{method:'POST',body:JSON.stringify({assessment:fields.get('assessment'),note:fields.get('note'),referral:fields.get('referral')})});notify('Clinical review saved.');await refresh();}catch(err){notify(err.message);}finally{btn.disabled=false;}
    }));
  }
  function patient(data) {
    const p=(data.patients||[])[0],rows=data.screenings||[];
    const records=rows.length?rows.map(r=>'<article class="panel" style="margin-bottom:14px"><div class="panelhead"><div><h2>Eye screening · '+esc(r.created_at)+'</h2><p class="hint">'+esc(r.county||'')+' '+esc(r.area||'')+'</p></div><span class="badge">'+(r.assessment?'Clinician reviewed':'Awaiting clinician review')+'</span></div><div class="panelbody">'+(r.assessment?'<p><b>Specialist assessment</b></p><p style="margin-top:7px;line-height:1.5">'+esc(r.assessment)+'</p><p style="margin-top:12px"><b>Follow-up:</b> '+esc(r.referral||'Discuss with your care team')+'</p>'+(r.clinical_note?'<p style="margin-top:8px">'+esc(r.clinical_note)+'</p>':''):'<p class="hint">Your screening is waiting for review. Contact your community health worker if you need help.</p>')+'</div></article>').join(''):'<div class="empty"><b>No screening records yet</b>Your records will appear after a community health worker creates them.</div>';
    return '<div class="head"><div><div class="eyebrow">My eye-care record</div><h1>Welcome, '+esc(p?p.name:'patient')+'</h1><p class="sub">View your screening history and specialist notes.</p></div></div><div class="cards">'+stat('Screenings',rows.length,'Recorded by your community health worker')+stat('Awaiting review',rows.filter(r=>!r.assessment).length,'Specialist review not complete')+stat('Reviewed',rows.filter(r=>r.assessment).length,'Clinical assessment recorded')+'</div>'+records+'<div class="alert info">For health concerns, contact your eye-care provider. This dashboard does not provide a diagnosis.</div>';
  }
  function countyDashboard(data) {
    const s=data.summary||{};
    const shown=n=>n==null?'Suppressed (<5)':esc(n);
    const follow=(s.follow_up||[]).map(r=>'<tr><td>'+esc(r.label)+'</td><td>'+shown(r.count)+'</td></tr>').join('')||'<tr><td colspan="2">No screening activity recorded</td></tr>';
    const months=(s.monthly||[]).map(r=>'<tr><td>'+esc(r.month)+'</td><td>'+shown(r.count)+'</td></tr>').join('')||'<tr><td colspan="2">No screening activity recorded</td></tr>';
    return '<div class="head"><div><div class="eyebrow">County health services · Devolved health reporting</div><h1>'+esc(s.county||'County')+' screening overview</h1><p class="sub">Aggregated service activity for your county. This account cannot access patient-level records.</p></div></div><div class="cards">'+stat('Patients registered',shown(s.patients),'County-level total')+stat('Screenings',shown(s.screenings),'All community screening activity')+stat('Awaiting specialist review',shown(s.awaiting_review),'Cases pending a clinician')+'</div><div class="grid"><div class="stack">'+panel('Follow-up summary','Counts are grouped across the county.', '<div class="tablewrap"><table><thead><tr><th>Follow-up status</th><th>Cases</th></tr></thead><tbody>'+follow+'</tbody></table></div>')+panel('Screenings by month','Most recent 12 months with recorded activity.', '<div class="tablewrap"><table><thead><tr><th>Month</th><th>Screenings</th></tr></thead><tbody>'+months+'</tbody></table></div>')+'</div><div class="stack">'+panel('Clinical review coverage','County-wide completion status.', '<div class="list"><div class="item"><b>Reviewed by a specialist</b><span class="badge">'+shown(s.reviewed)+'</span></div><div class="item"><b>Awaiting specialist review</b><span class="badge">'+shown(s.awaiting_review)+'</span></div></div>')+'<div class="alert info">'+esc(s.suppression_note||'Aggregate data only.')+' No patient names, identifiers, images, or individual model predictions are available in this dashboard.</div></div></div>';
  }
  function adminDashboard(data,me) {
    const options=COUNTIES.map(c=>'<option>'+esc(c)+'</option>').join('');
    const credential=latestStaffCredential?'<div class="alert info"><b>Share this temporary sign-in securely.</b><br>Username: <b>'+esc(latestStaffCredential.username)+'</b><br>Role: '+esc(latestStaffCredential.role)+(latestStaffCredential.county?' · '+esc(latestStaffCredential.county):'')+'<br>Temporary password: <b>'+esc(latestStaffCredential.temporary_password)+'</b><br>They must change it at first sign-in.</div>':'';
    const accounts=(data.users||[]).map(u=>'<tr><td><b>'+esc(u.username)+'</b></td><td>'+esc(u.role)+'</td><td>'+esc(u.county||'—')+'</td><td>'+esc(u.created_at)+'</td><td>'+(u.username===me.username?'Current account':'<button class="btn secondary reset-password" data-user="'+esc(u.username)+'">Reset password</button>')+'</td></tr>').join('')||'<tr><td colspan="5">No staff accounts yet.</td></tr>';
    const requests=(data.accessRequests||[]).map(r=>'<article class="item" style="display:block"><b>'+esc(r.full_name)+' · '+esc(r.username)+'</b><small>'+esc(r.requested_role)+' · '+esc(r.county||'No county requested')+'</small><small>'+esc(r.work_contact)+' · '+esc(r.organization)+'</small><p style="margin:8px 0;line-height:1.4"><b>Credential reference:</b> '+esc(r.credential_reference||'Not provided')+'<br><b>Issuer:</b> '+esc(r.credential_issuer||'Not provided')+'<br><b>Verification details:</b> '+esc(r.verification_details)+'</p><small>Requested '+esc(r.created_at)+'</small><div class="actions"><button class="btn primary approve-request" data-id="'+esc(r.id)+'" data-name="'+esc(r.full_name)+'">Approve</button><button class="btn secondary reject-request" data-id="'+esc(r.id)+'" data-name="'+esc(r.full_name)+'">Reject</button></div></article>').join('')||'<div class="empty"><b>No pending requests</b>New staff requests will appear here.</div>';
    const form='<form id="account-form" class="fields"><div class="field"><label for="account-username">Username</label><input id="account-username" required maxlength="80"></div><div class="field"><label for="account-role">Role</label><select id="account-role"><option value="chw">Community health worker</option><option value="doctor">Eye specialist / doctor</option><option value="county_official">County health official</option><option value="admin">System administrator</option></select></div><div class="field full hidden" id="account-county-field"><label for="account-county">County scope</label><select id="account-county">'+options+'</select></div><div class="field full">'+credential+'</div><div class="actions field full"><button class="btn primary" type="submit">Create account</button></div></form>';
    return '<div class="head"><div><div class="eyebrow">System access</div><h1>Account management</h1><p class="sub">Review staff requests and manage access. County officials only see aggregates for their assigned county.</p></div></div><div class="alert info">Verify work and professional details before approving a request. This administrator account cannot view patient records or images.</div>'+panel('Pending staff requests','Applicants choose their password; approval activates it.','<div class="list">'+requests+'</div>')+'<div class="grid" style="margin-top:16px"><div class="stack">'+panel('Create a staff account directly','For staff you have already verified. A temporary password must be changed at first sign-in.',form)+'</div><div class="stack">'+panel('Staff accounts','Patient accounts are created by community health workers.','<div class="tablewrap"><table><thead><tr><th>Username</th><th>Role</th><th>County scope</th><th>Created</th><th>Action</th></tr></thead><tbody>'+accounts+'</tbody></table></div>')+'</div></div>';
  }
  function bindAdmin(data) {
    const roleSelect=$('account-role'),countyField=$('account-county-field');
    roleSelect.addEventListener('change',()=>countyField.classList.toggle('hidden',roleSelect.value!=='county_official'));
    $('account-form').addEventListener('submit',async e=>{
      e.preventDefault();const button=e.currentTarget.querySelector('[type=submit]');button.disabled=true;
      try{latestStaffCredential=await api('/api/users',{method:'POST',body:JSON.stringify({username:$('account-username').value,role:roleSelect.value,county:roleSelect.value==='county_official'?$('account-county').value:''})});notify('Staff account created.');await refresh();}
      catch(err){notify(err.message);}finally{button.disabled=false;}
    });
    document.querySelectorAll('.reset-password').forEach(button=>button.addEventListener('click',async()=>{
      if(!confirm('Issue a new temporary password for '+button.dataset.user+'? Their current password will stop working.'))return;
      button.disabled=true;try{latestStaffCredential=await api('/api/users/'+encodeURIComponent(button.dataset.user)+'/reset-password',{method:'POST',body:'{}'});notify('Temporary password created. Share it securely.');await refresh();}catch(err){notify(err.message);}finally{button.disabled=false;}
    }));
    document.querySelectorAll('.approve-request').forEach(button=>button.addEventListener('click',async()=>{
      if(!confirm('Approve '+button.dataset.name+' only after independently checking their ID or professional credential, role, and organization?'))return;
      const verificationNote=prompt('Record how you verified the applicant\'s credential (for example, checked with the issuing organization):');
      if(!verificationNote||verificationNote.trim().length<6){notify('A verification note is required before approval.');return;}
      button.disabled=true;try{await api('/api/access-requests/'+encodeURIComponent(button.dataset.id)+'/approve',{method:'POST',body:JSON.stringify({verification_note:verificationNote.trim()})});notify('Request approved. The applicant can sign in with the password they chose.');await refresh();}catch(err){notify(err.message);}finally{button.disabled=false;}
    }));
    document.querySelectorAll('.reject-request').forEach(button=>button.addEventListener('click',async()=>{
      if(!confirm('Reject the access request from '+button.dataset.name+'?'))return;
      button.disabled=true;try{await api('/api/access-requests/'+encodeURIComponent(button.dataset.id)+'/reject',{method:'POST',body:'{}'});notify('Request rejected.');await refresh();}catch(err){notify(err.message);}finally{button.disabled=false;}
    }));
  }
  async function start() {
    if(token()){await load();return;}
    try{const status=await api('/setup/status');screens(status.setup_required?'setup':'login');}
    catch(err){screens('login');errorAt('login-error',err.message);}
  }
  start();
})();
