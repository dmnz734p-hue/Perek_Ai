import json
import unittest
from unittest.mock import patch
from perekup import llm
from perekup.model_bundle import MODEL_DIGEST


class LLMTests(unittest.TestCase):
    def status(self,model='qwen3.5:9b'):
        return {'installed':True,'digest':MODEL_DIGEST}

    def test_local_draft_keeps_sent_history_and_excludes_unapproved(self):
        history=[{'role':'assistant','body':'old draft','status':'superseded'},
                 {'role':'assistant','body':'actually sent question','status':'owner_confirmed_sent'},
                 {'role':'seller','body':'original answer','status':'recorded'}]
        with patch.object(llm,'local_status',return_value=self.status()), patch.object(llm,'_json',return_value={'done':True,'model':'qwen3.5:9b','message':{'content':'{"text":"Какую цену за наличные вы готовы обсуждать?"}'}}) as request:
            self.assertEqual(llm.draft_local({'title':'test'},history),'Какую цену за наличные вы готовы обсуждать?')
        payload=request.call_args.args[1]
        data=json.loads(payload['messages'][1]['content'])
        self.assertEqual([r['body'] for r in data['conversation']],['actually sent question','original answer'])
        self.assertFalse(payload['stream'])

    def test_uninstalled_model_does_not_trigger_download(self):
        with patch.object(llm,'local_status',return_value={'installed':False}),patch.object(llm,'_json') as call:
            with self.assertRaises(RuntimeError):llm.draft_local({},[])
            call.assert_not_called()

    def test_fallback_digest_is_checked_for_ollama(self):
        with patch.object(llm,'local_status',return_value={'installed':True,'digest':'different'}),patch.object(llm,'_json') as call:
            with self.assertRaises(RuntimeError):llm.draft_local({},[],'qwen3.5:0.8b')
            call.assert_not_called()

    def test_incomplete_or_wrong_model_or_schema_cannot_be_saved(self):
        cases=[{'done':False,'model':'qwen3.5:9b','message':{'content':'{"text":"draft"}'}},
               {'done':True,'model':'other','message':{'content':'{"text":"draft"}'}},
               {'done':True,'model':'qwen3.5:9b','message':{'content':'{"text":"draft","shell":"something"}'}},
               {'done':True,'model':'qwen3.5:9b','message':{'content':'{"text":""}'}},
               {'done':True,'model':'qwen3.5:9b','message':{'content':'not JSON'}}]
        for result in cases:
            with self.subTest(result=result),patch.object(llm,'local_status',return_value=self.status()),patch.object(llm,'_json',return_value=result):
                with self.assertRaises(RuntimeError):llm.draft_local({},[])

    def test_unknown_model_backend_or_method_is_rejected(self):
        for kwargs in ({'model':'remote:cloud'},{'backend':'http://evil.invalid'},{'backend':'llama_cpp','model':'qwen3.5:27b'}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):llm.draft_local({},[],**kwargs)
        with self.assertRaises(ValueError):llm._json('/api/pull')

    def test_busy_does_not_start_second_inference(self):
        llm._INFERENCE.acquire()
        try:
            with self.assertRaises(RuntimeError):llm.draft_local({},[])
        finally:llm._INFERENCE.release()

    def test_llama_cpp_response_and_auth_are_typed(self):
        with patch.object(llm,'local_status',return_value=self.status()),patch.object(llm,'_json',return_value={'choices':[{'finish_reason':'stop','message':{'content':'{"text":"Документы на ваше имя?"}'}}]}) as request:
            text=llm.draft_local({},[],'qwen3.5:0.8b','llama_cpp','generated-test-key')
        self.assertEqual(text,'Документы на ваше имя?')
        self.assertEqual(request.call_args.args[0],'/v1/chat/completions')
        self.assertEqual(request.call_args.args[3:],('llama_cpp','generated-test-key'))

    def test_llama_cpp_tool_call_is_not_executed_or_accepted(self):
        with patch.object(llm,'local_status',return_value=self.status()),patch.object(llm,'_json',return_value={'choices':[{'finish_reason':'stop','message':{'content':'{"text":"draft"}','tool_calls':[{'name':'shell'}]}}]}):
            with self.assertRaises(RuntimeError):llm.draft_local({},[],'qwen3.5:0.8b','llama_cpp')

    def test_transport_proxy_is_disabled_and_error_does_not_leak_prompt(self):
        with patch.object(llm.urllib.request,'build_opener') as build:
            build.return_value.open.side_effect=OSError('private prompt text')
            with self.assertRaisesRegex(RuntimeError,'^Локальная модель недоступна') as error:
                llm._json('/api/chat',{'private':'content'})
            self.assertNotIn('private',str(error.exception))
            proxy=build.call_args.args[0]
            self.assertEqual(proxy.proxies,{})

    def test_model_question_cannot_introduce_numeric_price_or_commitment(self):
        for text in ('Предлагаю 850000 рублей','Я приеду завтра','Готов внести задаток','Есть фото 2 дверей?'):
            result={'done':True,'model':'qwen3.5:9b','message':{'content':json.dumps({'text':text})}}
            with self.subTest(text=text),patch.object(llm,'local_status',return_value=self.status()),patch.object(llm,'_json',return_value=result):
                with self.assertRaisesRegex(RuntimeError,'содержит число'):llm.draft_local({},[])

    def test_real_fallback_echo_without_question_is_rejected(self):
        result={'done':True,'model':'qwen3.5:9b','message':{'content':json.dumps({'text':'Мотор и коробка исправны. Две двери под покраску.'})}}
        with patch.object(llm,'local_status',return_value=self.status()),patch.object(llm,'_json',return_value=result):
            with self.assertRaisesRegex(RuntimeError,'законченный вопрос'):llm.draft_local({},[])

    def test_ollama_tool_call_or_malformed_message_is_rejected(self):
        for message in ({'content':'{"text":"Ваше имя в ПТС?"}','tool_calls':[{'function':{'name':'shell'}}]}, [], None):
            result={'done':True,'model':'qwen3.5:9b','message':message}
            with self.subTest(message=message),patch.object(llm,'local_status',return_value=self.status()),patch.object(llm,'_json',return_value=result):
                with self.assertRaises(RuntimeError): llm.draft_local({},[])
