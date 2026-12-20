import {createContext,useCallback,useContext,useEffect,useState,useSyncExternalStore} from 'react';
import type {Dispatch,SetStateAction} from 'react';
import type {FrontendPort,JsonValue,Slot,State,UiMessage} from '@display/core';
import {emptySlot} from '@display/core';
const Context=createContext<FrontendPort|null>(null);
export const DisplayProvider=Context.Provider;
export function useDisplay(){const port=useContext(Context);if(!port)throw Error('DisplayProvider is required');return port;}
import {action} from './action';
const empty=emptySlot();
export function useSlot(target:string):Slot {
 const port=useDisplay();
 const read=useCallback(()=>(port.snapshot() as State).targets[target]??empty,[port,target]);
 return useSyncExternalStore(port.subscribe,read,read);
}
export function useValue<T>(target:string,key:string,initial:T|(()=>T)):[T,Dispatch<SetStateAction<T>>]{
 const port=useDisplay();
 const [fallback]=useState(initial);
 const read=useCallback(()=>{
  const values=port.snapshot().targets?.[target]?.values;
  return values&&key in values?values[key] as unknown as T:fallback;
 },[port,target,key,fallback]);
 const value=useSyncExternalStore(port.subscribe,read,read);
 useEffect(()=>{
  if(!(key in (port.snapshot().targets?.[target]?.values??{}))){
   void port.dispatch(action('edit',target,{[key]:fallback}));
  }
 },[port,target,key,fallback]);
 const set=useCallback((next:SetStateAction<T>)=>{
  const saved=port.snapshot().targets?.[target]?.values?.[key];
  const before=saved===undefined?fallback:saved as unknown as T;
  const result=typeof next==='function'?(next as (v:T)=>T)(before):next;
  void port.dispatch(action('edit',target,{[key]:result}));
 },[port,target,key,fallback]);
 return [value,set];
}
// The display owns pending requests and immutable responses. A response's age
// starts when it arrives and ends when its slot is released.
const received = new WeakMap<object, number>();

export function useOperation<T>(target:string,operation:string,data:unknown={},enabled=true,automatic=true,hint:{fresh?:number}={}){
 const port=useDisplay(),slot=useSlot(target),identity=JSON.stringify(data);
 const fresh=hint.fresh??0;
 const invoke=useCallback((input?:unknown)=>{
  const body=input===undefined?JSON.parse(identity):input;
  return port.dispatch(action('invoke',target,body,operation)).then(state=>{
   const result=state.targets?.[target];
   const values=result?.values?.[operation];
   if(Array.isArray(values)&&result?.operations?.[operation]?.status==='succeeded'&&!received.has(values)){
    received.set(values,Date.now());
   }
   return state;
  });
 },[port,target,operation,identity]);
 useEffect(()=>{
  if(!automatic||!enabled)return;
  if(fresh>0){
   const current=port.snapshot().targets?.[target];
   const request=current?.operations?.[operation];
   if(request?.status==='pending'&&JSON.stringify(request.input)===identity)return;
   const values=current?.values?.[operation];
   if(request?.status==='succeeded'&&JSON.stringify(request.result_input)===identity&&Array.isArray(values)
     &&Date.now()-(received.get(values)??0)<fresh)return;
  }
  void invoke();
  if(!fresh)return()=>{void port.dispatch(action('reset',target,{}));};
 },[invoke,enabled,automatic,port,target,operation,identity,fresh]);
 const status=slot.operations[operation]?.status??'idle';
 const valid=JSON.stringify(slot.operations[operation]?.result_input)===identity;
 const values=valid?slot.values[operation] as JsonValue[]|undefined:undefined;
 const requestId=slot.operations[operation]?.request_id??undefined;
 // The core marks an operation unavailable when its declared `requires` check
 // no longer matches the input it was approved for. That flag is the single
 // answer to "may this be invoked now", so views read it instead of rebuilding
 // the rule from the form.
 const available=(slot.operations[operation] as {available?:boolean}|undefined)?.available!==false;
 const message:UiMessage|undefined=requestId
  ? slot.messages.find(item=>item.correlation_id===requestId&&item.kind!=='problem')
  : undefined;
 return {
  value:values?.[0] as unknown as T|undefined,status,available,requestId,
  expiresAt:values?(received.get(values)??0)+fresh:0,
  // True when the value on hand was produced by exactly the input the caller is
  // holding now. A view uses it to say "this conclusion is stale" without
  // inventing its own comparison rule.
  matched:valid,
  error:slot.problems.map(p=>p.title).join('；'),invoke,
  message,presentation:message?.presentation??undefined,
  kind:message?.kind,extensions:message?.extensions,links:message?.links,
  messages:slot.messages,
 };
}
