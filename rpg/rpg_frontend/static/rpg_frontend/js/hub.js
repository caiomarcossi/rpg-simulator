const audioContext=typeof AudioContext!=="undefined"?new AudioContext():null;
const masterGain=audioContext?audioContext.createGain():null;
if(masterGain){
masterGain.gain.value=0.4;
masterGain.connect(audioContext.destination);
}
const soundCache={};
let pendingSound=null;

function resumeAudioContext(){
if(!audioContext || audioContext.state!=="suspended") return;
audioContext.resume().then(function(){
if(pendingSound){
const s=pendingSound;
pendingSound=null;
playSound(s);
}
});
}
document.addEventListener("click",resumeAudioContext,{capture:true});
document.addEventListener("keydown",resumeAudioContext,{capture:true});

function playSound(soundId){
if(!audioContext) return;
if(audioContext.state==="suspended"){
pendingSound=soundId;
return;
}
if(soundCache[soundId]){
const source=audioContext.createBufferSource();
source.buffer=soundCache[soundId];
source.connect(masterGain);
source.start(0);
return;
}
fetch("/rpg/sounds/"+soundId+"/",{credentials:"same-origin"})
.then(function(response){
if(!response.ok) return;
return response.arrayBuffer();
})
.then(function(buffer){
if(!buffer) return;
audioContext.decodeAudioData(buffer,function(decoded){
soundCache[soundId]=decoded;
const source=audioContext.createBufferSource();
source.buffer=decoded;
source.connect(masterGain);
source.start(0);
});
})
.catch(function(){});
}

const historyElement=document.getElementById("history");
const historyAnnouncements=document.getElementById("historyAnnouncements");
const actionsMenu=document.getElementById("actionsMenu");
const connectionStatus=document.getElementById("connectionStatus");
const chatArea=document.getElementById("chatArea");
const chatBox=document.getElementById("chatBox");
const promptArea=document.getElementById("promptArea");
const promptBox=document.getElementById("promptBox");
const promptLabel=document.getElementById("promptLabel");
const formSection=document.getElementById("formSection");
const formTitle=document.getElementById("formTitle");
const formArea=document.getElementById("formArea");
const formFields=document.getElementById("formFields");
const formSubmitBtn=document.getElementById("formSubmitBtn");
const formCancelBtn=document.getElementById("formCancelBtn");

let historyValue="";
let inputMode=null;
let formSpec=null;
let activeMessages={};
let activeSocket=null;
let activeMode=null;

function addHistory(message){
if(!message) return;
const previousValue=historyValue;
const separator=previousValue?"\n":"";
const isReadingHistory=document.activeElement===historyElement;
const wasAtEnd=historyElement.scrollTop+historyElement.clientHeight>=historyElement.scrollHeight-1;
const selectionStart=historyElement.selectionStart;
const selectionEnd=historyElement.selectionEnd;
const scrollTop=historyElement.scrollTop;
historyValue=previousValue+separator+message;
historyElement.value=historyValue;
if(isReadingHistory){
historyElement.selectionStart=selectionStart;
historyElement.selectionEnd=selectionEnd;
historyElement.scrollTop=scrollTop;
}else{
historyElement.selectionStart=historyElement.value.length;
historyElement.selectionEnd=historyElement.value.length;
}
if(wasAtEnd&&!isReadingHistory){
historyElement.scrollTop=historyElement.scrollHeight;
}
const p=document.createElement("p");
p.textContent=message;
historyAnnouncements.appendChild(p);
}

function restoreHistoryValue(){
if(historyElement.value===historyValue) return;
const selectionStart=Math.min(historyElement.selectionStart,historyValue.length);
const selectionEnd=Math.min(historyElement.selectionEnd,historyValue.length);
historyElement.value=historyValue;
historyElement.selectionStart=selectionStart;
historyElement.selectionEnd=selectionEnd;
}

function showPrompt(prompt,action,value){
hideForm();
inputMode={action:action};
promptLabel.textContent=prompt;
promptArea.hidden=false;
promptBox.value=value||"";
promptBox.focus();
if(value) promptBox.select();
}

function hidePrompt(){
inputMode=null;
promptArea.hidden=true;
promptBox.value="";
}

function fieldWrapId(name){
return "field_"+name;
}

function getFormValues(){
const values={};
formFields.querySelectorAll("[name]").forEach(function(el){
values[el.name]=el.value;
});
return values;
}

function updateConditionalFields(){
if(!formSpec) return;
const values=getFormValues();
formSpec.fields.forEach(function(field){
const wrap=document.getElementById(fieldWrapId(field.name)+"_wrap");
if(!wrap) return;
let visible=true;
if(field.conditional){
visible=String(values[field.conditional.field])===String(field.conditional.equals);
}
wrap.hidden=!visible;
const input=document.getElementById(fieldWrapId(field.name));
if(input) input.required=!!(field.required&&visible);
});
}

function showForm(spec){
hidePrompt();
formSpec=spec;
formTitle.textContent=spec.title||"";
formFields.replaceChildren();
formSubmitBtn.textContent=spec.submit_label||"Salvar";
if(spec.cancel_action){
formCancelBtn.hidden=false;
formCancelBtn.textContent=spec.cancel_label||"Cancelar";
}else{
formCancelBtn.hidden=true;
}
(spec.fields||[]).forEach(function(field){
const wrap=document.createElement("div");
wrap.id=fieldWrapId(field.name)+"_wrap";
wrap.className="form-field";
const label=document.createElement("label");
label.textContent=field.label;
label.setAttribute("for",fieldWrapId(field.name));
let input;
if(field.type==="textarea"){
input=document.createElement("textarea");
}else if(field.type==="select"){
input=document.createElement("select");
(field.options||[]).forEach(function(opt){
const o=document.createElement("option");
o.value=opt.value;
o.textContent=opt.label;
if(String(opt.value)===String(field.value)) o.selected=true;
input.appendChild(o);
});
}else{
input=document.createElement("input");
input.type=field.type==="number"?"number":"text";
if(field.type==="number"){
if(field.min!==undefined&&field.min!==null) input.min=field.min;
if(field.max!==undefined&&field.max!==null) input.max=field.max;
}
}
input.id=fieldWrapId(field.name);
input.name=field.name;
if(field.type!=="select") input.value=field.value===undefined||field.value===null?"":field.value;
if(field.required) input.required=true;
input.addEventListener("change",updateConditionalFields);
wrap.appendChild(label);
wrap.appendChild(input);
formFields.appendChild(wrap);
});
updateConditionalFields();
formSection.hidden=false;
const firstField=formFields.querySelector("input,select,textarea");
if(firstField) firstField.focus();
}

function hideForm(){
formSpec=null;
formSection.hidden=true;
formFields.replaceChildren();
}

function renderActions(actions,keepFocus){
if(!keepFocus){ hidePrompt(); hideForm(); }
const previousButtons=getActionButtons();
const previousIndex=previousButtons.indexOf(document.activeElement);
actionsMenu.replaceChildren();
actions.forEach(function(action,index){
if(!action.type || !action.label) return;
const button=document.createElement("button");
button.type="button";
button.textContent=action.label;
button.tabIndex=index===0?0:-1;
button.addEventListener("click",function(){ handleAction(action); });
button.addEventListener("keydown",handleActionKeydown);
actionsMenu.appendChild(button);
});
const buttons=getActionButtons();
if(!buttons.length) return;
if(keepFocus){
if(previousIndex!==-1) focusActionButton(Math.min(previousIndex,buttons.length-1));
}else{
focusActionButton(0);
}
}

function getActionButtons(){
return Array.from(actionsMenu.querySelectorAll("button"));
}

function focusActionButton(index){
const buttons=getActionButtons();
if(!buttons.length) return;
const targetIndex=(index+buttons.length)%buttons.length;
buttons.forEach(function(button,buttonIndex){
button.tabIndex=buttonIndex===targetIndex?0:-1;
});
buttons[targetIndex].focus();
}

function handleActionKeydown(event){
const buttons=getActionButtons();
const currentIndex=buttons.indexOf(event.currentTarget);
if(event.key==="ArrowRight"||event.key==="ArrowDown"){
event.preventDefault();
focusActionButton(currentIndex+1);
return;
}
if(event.key==="ArrowLeft"||event.key==="ArrowUp"){
event.preventDefault();
focusActionButton(currentIndex-1);
return;
}
if(event.key==="Home"){ event.preventDefault(); focusActionButton(0); return; }
if(event.key==="End"){ event.preventDefault(); focusActionButton(buttons.length-1); }
}

function handleAction(action){
if(action.type==="download"){
window.open(action.url,"_blank");
return;
}
if(action.type==="hub.disconnect"){
try{
if(activeSocket && activeSocket.readyState===WebSocket.OPEN){
activeSocket.send(JSON.stringify({type:"hub.disconnect"}));
}
}catch(e){}
window.location.href=action.landing_url;
return;
}
if(action.type==="hub.exit"){
try{
if(activeSocket && activeSocket.readyState===WebSocket.OPEN){
activeSocket.send(JSON.stringify({type:"hub.exit"}));
}
}catch(e){}
window.location.href=action.logout_url;
return;
}
if(action.type==="table.join.select"){
if(activeSocket && activeSocket.readyState===WebSocket.OPEN){
activeSocket.send(JSON.stringify({type:"table.join",table_token:action.table_token}));
}
return;
}
if(activeSocket && activeSocket.readyState===WebSocket.OPEN){
const msg={};
for(const k in action){ if(k!=="label") msg[k]=action[k]; }
activeSocket.send(JSON.stringify(msg));
}
}

function handleMessage(event){
let data;
try{ data=JSON.parse(event.data); }
catch(e){ addHistory(activeMessages.client_invalid_message||""); return; }
if(data.sound) playSound(data.sound);
if(data.type==="hub.history"||data.type==="message.private"){
addHistory(data.message);
return;
}
if(data.type==="hub.menu"){
if(data.message) addHistory(data.message);
renderActions(data.actions||[],data.focus===false);
return;
}
if(data.type==="hub.input"){
addHistory(data.prompt);
showPrompt(data.prompt,data.action,data.value);
return;
}
if(data.type==="hub.form"){
if(data.message) addHistory(data.message);
showForm(data);
return;
}
if(data.type==="player.connected"||data.type==="player.disconnected"){
return;
}
if(activeMode==="hub") handleHubPayload(data);
else handleTablePayload(data);
}

function handleHubPayload(data){
if(data.type==="hub.connected"){
activeMessages=data.messages||{};
connectionStatus.textContent=data.message;
addHistory(data.message);
renderActions(data.actions||[]);
return;
}
if(data.type==="hub.menu"){
if(data.message) addHistory(data.message);
renderActions(data.actions||[]);
return;
}
if(data.type==="hub.table_list"){
if(!data.tables||!data.tables.length){
addHistory(data.empty_message||"");
return;
}
const listActions=data.tables.map(function(t){
return {type:"table.join.select",table_token:t.token,label:t.label};
});
listActions.push({type:"hub.main",label:data.cancel_label});
renderActions(listActions);
return;
}
if(data.type==="table.created"||data.type==="table.joined"){
addHistory(data.message);
connectTable(data.table_token);
return;
}
if(data.type==="player.connected"||data.type==="player.disconnected"){
return;
}
if(data.type==="error") addHistory(data.message);
}

function handleTablePayload(data){
if(data.type==="table.connected"){
activeMessages=data.messages||{};
connectionStatus.textContent=data.message;
addHistory(data.message);
renderActions(data.actions||[]);
return;
}
if(data.type==="table.left"){
connectHub();
return;
}
if(data.type==="chat.message"||data.type==="player.left"){
addHistory(data.message);
return;
}
if(data.type==="error") addHistory(data.message);
}

function buildSocket(url){
const protocol=window.location.protocol==="https:"?"wss":"ws";
return new WebSocket(protocol+"://"+window.location.host+url);
}

function openSocket(url,mode){
hidePrompt();
hideForm();
const socket=buildSocket(url);
socket.addEventListener("message",handleMessage);
socket.addEventListener("open",function(){
const old=activeSocket;
activeSocket=socket;
activeMode=mode;
hidePrompt();
hideForm();
if(old && old!==socket){
old.removeEventListener("message",handleMessage);
if(old.readyState===WebSocket.OPEN){
try{ old.close(); }catch(e){}
}
}
});
socket.addEventListener("close",function(){
if(activeSocket!==socket) return;
addHistory(activeMessages.connection_closed||"");
if(mode==="table") connectHub();
});
}

function connectHub(){
openSocket("/ws/rpg/hub/","hub");
}

function connectTable(tableToken){
openSocket("/ws/rpg/table/"+tableToken+"/","table");
}

historyElement.addEventListener("beforeinput",function(e){ e.preventDefault(); });
historyElement.addEventListener("paste",function(e){ e.preventDefault(); });
historyElement.addEventListener("cut",function(e){ e.preventDefault(); });
historyElement.addEventListener("drop",function(e){ e.preventDefault(); });
historyElement.addEventListener("input",restoreHistoryValue);

promptBox.addEventListener("keydown",function(event){
if(event.key==="Escape"){
event.preventDefault();
hidePrompt();
sendCurrentActionsRequest();
}
});

promptArea.addEventListener("submit",function(event){
event.preventDefault();
if(!inputMode) return;
const value=promptBox.value.trim();
if(!activeSocket || activeSocket.readyState!==WebSocket.OPEN) return;
const action=inputMode.action;
hidePrompt();
activeSocket.send(JSON.stringify({type:action,value:value}));
});

formArea.addEventListener("keydown",function(event){
if(event.key==="Escape"){
event.preventDefault();
cancelForm();
}
});

formArea.addEventListener("submit",function(event){
event.preventDefault();
if(!formSpec) return;
if(!activeSocket || activeSocket.readyState!==WebSocket.OPEN) return;
const values=getFormValues();
const action=formSpec.action;
hideForm();
activeSocket.send(JSON.stringify({type:action,fields:values}));
});

formCancelBtn.addEventListener("click",function(){
cancelForm();
});

function cancelForm(){
if(!formSpec){ hideForm(); return; }
const cancelAction=formSpec.cancel_action;
const cancelData=formSpec.cancel_data||{};
hideForm();
if(cancelAction && activeSocket && activeSocket.readyState===WebSocket.OPEN){
activeSocket.send(JSON.stringify(Object.assign({type:cancelAction},cancelData)));
}else{
sendCurrentActionsRequest();
}
}

function sendCurrentActionsRequest(){
if(!activeSocket || activeSocket.readyState!==WebSocket.OPEN) return;
const type=activeMode==="table"?"game.wizard.cancel":"hub.main";
activeSocket.send(JSON.stringify({type:type}));
}

chatArea.addEventListener("submit",function(event){
event.preventDefault();
const message=chatBox.value.trim();
chatBox.value="";
if(!message) return;
if(!activeSocket || activeSocket.readyState!==WebSocket.OPEN) return;
const type=activeMode==="table"?"chat.send":"hub.chat";
activeSocket.send(JSON.stringify({type:type,message:message}));
});

(function init(){
const initialTableElement=document.getElementById("initialTable");
const initialTableToken=initialTableElement?JSON.parse(initialTableElement.textContent):null;
if(initialTableToken){
connectTable(initialTableToken);
}else{
connectHub();
}
})();
