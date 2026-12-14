'use strict';
const $=id=>document.getElementById(id);
$('httpWarning').hidden=location.protocol==='https:';
$('loginForm').onsubmit=async e=>{
 e.preventDefault();const b=$('loginSubmit');if(b.disabled)return;b.disabled=true;
 $('loginError').hidden=true;
 try{
  const r=await fetch('/api/login',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Gateway-Action':'1','X-Gateway-Browser':'1'},body:JSON.stringify({username:$('loginUser').value,password:$('loginPassword').value,remember:$('rememberLogin').checked})});
  const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'登录失败');
  $('loginPassword').value='';location.replace('/');
 }catch(e){$('loginError').textContent=e.message||'登录失败';$('loginError').hidden=false}finally{b.disabled=false}
};
