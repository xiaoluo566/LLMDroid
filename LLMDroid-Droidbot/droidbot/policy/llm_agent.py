import os.path
from enum import Enum
import threading
import json
from concurrent.futures import Future
import time
from queue import Queue, Empty
from typing import Optional, TYPE_CHECKING, TypedDict
from openai import OpenAI

from ..desc.action_type import ActionType
from ..utils import save_content_to_file
from .prompt import *
from ..input_event import SetTextEvent
from ..maestro.guidance_pool import guidance_overview

if TYPE_CHECKING:
    from ..desc.state_cluster import StateCluster
    from ..desc.device_state import DeviceState
    from ..app import App
    from ..desc.utg import UTG
    from ..desc.widget import Widget

from ..global_log import get_logger


class QuestionMode(Enum):
    OVERVIEW = 0
    GUIDE = 1
    TEST_FUNCTION = 2
    EXPLORE = 3
    REANALYSIS = 4


class GUIRequestError(RuntimeError):
    """A GUI model job could not deliver a usable result."""


class QuestionPayload:
    def __init__(self, mode, cluster: Optional['StateCluster'] = None,
                 state: Optional['DeviceState'] = None,
                 first_func_execution: bool = True):
        self.mode: QuestionMode = mode
        self.cluster: Optional['StateCluster'] = cluster
        self.state: Optional['DeviceState'] = state
        self.first_func_execution: bool = first_func_execution


class TopCluster(TypedDict):
    Overview: str
    FunctionList: list[str]


class WidgetInfo(TypedDict):
    function: str
    state: 'DeviceState'
    importance: int
    widget: 'Widget'


class LLMAgent:

    MODEL_STR = 'gpt-4o'
    BASE_URL = 'https://api.openai.com/v1'
    REQUEST_TIMEOUT_SECONDS = 60
    REQUEST_ATTEMPTS = 2

    def __init__(self, app: 'App', utg: 'UTG'):
        self.logger = get_logger()
        self.__app: 'App' = app
        self.__utg: 'UTG' = utg
        self.__QA_file = os.path.join(self.__app.output_dir, 'LLM_QA.txt')
        with open(self.__QA_file, 'w', encoding='utf-8') as file:
            file.write(f"package: {self.__app.package_name}\n")
            file.write('=' * 20 + '\n')
        self.__start_prompt = ''
        # read from config file
        with open('./config.json', mode='r', encoding='utf-8') as file:
            config = json.load(file)
            self.__app_name = config['AppName']
            self.__app_desc = config['Description']
            api_key = (os.environ.get('LLMDROID_API_KEY') or os.environ.get('OPENAI_API_KEY')
                       or config.get('ApiKey'))
            if 'Model' in config:
                LLMAgent.MODEL_STR = config['Model']
            if 'BaseUrl' in config:
                LLMAgent.BASE_URL = config['BaseUrl']
            self.__start_prompt = f"I'm now testing an app called {self.__app_name} on Android.\n{self.__app_desc}\n"
        # init client
        self.__client = OpenAI(api_key=api_key, base_url=self.BASE_URL,
                               timeout=self.REQUEST_TIMEOUT_SECONDS, max_retries=0)

        # overview
        self.__top_valued_cluster: list['StateCluster'] = []
        self.__p2: int = 10

        self.__future: Future = None

        self.__tested_functions: set[str] = set()
        self.__target_id: int = -1
        self.__target_func: str = ''
        self.__executed_events: list[str] = []

        #
        self.__queue = Queue()
        self.__low_queue = Queue()
        self.__question_remained: int = 0
        self.__questions = threading.Condition()

        self.__work_thread = threading.Thread(target=self.__work_loop, daemon=True)
        self.__work_thread.start()
        self.logger.info("Start child thread")

    def maestro_backend(self):
        from ..maestro.decision_backend import OpenAICompatibleBackend
        return OpenAICompatibleBackend(self.__client, self.MODEL_STR)

    def maestro_ranked_clusters(self):
        return tuple(self.__top_valued_cluster[:self.__p2])

    def is_child_thread_alive(self) -> bool:
        return self.__work_thread.is_alive()

    def push_to_queue(self, payload: QuestionPayload):
        """
        call from main thread
        """

        if payload.mode != QuestionMode.REANALYSIS:
            with self.__questions:
                self.__question_remained += 1
            self.__queue.put(payload)
            self.logger.info(f"Push a question to high priority queue, remains: {self.__queue.qsize()}")
        else:
            if payload.cluster in self.__top_valued_cluster[:self.__p2]:
                with self.__questions:
                    self.__question_remained += 1
                self.__low_queue.put(payload)
                self.logger.info(f"Push a question to low priority queue, remains: {self.__low_queue.qsize()}")

    def __work_loop(self):
        while True:
            try:
                payload = self.__queue.get(timeout=1)
                self.logger.info("Consumed from high priority queue")
            except Empty:
                try:
                    payload = self.__low_queue.get(timeout=1)
                    self.logger.info("Consumed from low priority queue")
                except Empty:
                    continue
            self.__process_question(payload)

    def __process_question(self, payload):
        mode = payload.mode
        pending_result = self.__future if mode in (QuestionMode.GUIDE, QuestionMode.TEST_FUNCTION) else None
        try:
            if mode == QuestionMode.OVERVIEW:
                self.__ask_for_overview(payload)
            elif mode == QuestionMode.GUIDE:
                self.__ask_for_guidance(payload)
            elif mode == QuestionMode.TEST_FUNCTION:
                self.__ask_for_test_function(payload)
            elif mode == QuestionMode.REANALYSIS:
                self.__ask_for_reanalysis(payload)
        except Exception as exc:
            self.logger.error("[GUIModel] task_failed mode=%s error=%s", mode.name, type(exc).__name__)
            if pending_result is not None and not pending_result.done():
                pending_result.set_exception(GUIRequestError('GUI model request failed'))
        else:
            self.logger.info("[GUIModel] task_succeeded mode=%s", mode.name)
        finally:
            with self.__questions:
                self.__question_remained -= 1
                self.__questions.notify_all()

    def wait_until_queue_empty(self, timeout=None):
        self.logger.info("Wait until queue is empty...")
        with self.__questions:
            ready = self.__questions.wait_for(lambda: self.__question_remained == 0, timeout)
        self.logger.info("question all done" if ready else "GUI summaries still pending; use ready candidates")
        return ready

    def __ask_for_overview(self, payload: QuestionPayload):
        if payload.cluster is None:
            raise GUIRequestError('GUI model request lacks a page cluster')

        self.logger.info(f"Ask for StateCluster's overview")
        # time.sleep(3)
        # self.logger.debug("debug: Ask for StateCluster's overview, over")
        # return
        prompt = self.__start_prompt + function_explanation + input_explanation_overview
        prompt += "\n```HTML Description\n"
        prompt += payload.cluster.to_description()[:7000] + "\n"
        prompt += "```\n"

        if len(self.__top_valued_cluster) >= 5:
            # ask gpt to maintain the M list
            prompt += required_output_overview
            count = 0
            top5: dict[str, TopCluster] = {}
            for cluster in self.__top_valued_cluster:
                if cluster.has_untested_function():
                    cluster.write_overview_top5_tojson(top5)
                    count += 1
                    if count == 5:
                        break
            prompt += f"Current State: {payload.cluster.get_id()}\n"
            prompt += f"Five other States:\n{json.dumps(top5, ensure_ascii=False, indent=4)}\n"
            prompt += required_output_overview_summary + answer_format_overview
        else:
            prompt += required_output_overview2 + required_output_overview_summary2 + answer_format_overview2

        json_resp = self.__get_response(prompt)

        if not isinstance(json_resp.get('Overview'), str) or not isinstance(json_resp.get('Function List'), dict):
            raise GUIRequestError('GUI model request returned an invalid overview')
        rankings = self.__overview_rankings(payload.cluster, json_resp)
        payload.cluster.update_from_overview(json_resp)
        self.__top_valued_cluster = rankings

    def __overview_rankings(self, current, response):
        previous = {cluster.get_id(): cluster for cluster in self.__top_valued_cluster}
        known = {**previous, current.get_id(): current}
        if len(previous) < 5:
            return list(known.values())
        order = response.get('Top5', response.get('Top 5'))
        if not isinstance(order, list) or len(order) > 5:
            raise GUIRequestError('GUI model request returned invalid page rankings')
        selected = {}
        for entry in order:
            if isinstance(entry, str) and entry.startswith('State') and entry[5:].isdecimal():
                entry = int(entry[5:])
            if type(entry) is not int or entry not in known:
                raise GUIRequestError('GUI model request ranked an unknown page')
            selected[entry] = known[entry]
        return list({**selected, **known}.values())

    def __ask_for_guidance(self, payload: QuestionPayload):
        self.logger.info("Ask for guidance")
        prompt = self.__start_prompt + input_explanation_guidance

        cluster_info = guidance_overview(self.__top_valued_cluster[:self.__p2])
        prompt += f"\n```State Information\n{json.dumps(cluster_info, ensure_ascii=False, indent=4)}\n```\n"

        # tested functions
        prompt += required_output_guidance1 + "{"
        for func in self.__tested_functions:
            prompt += f"{func}, "
        prompt += "}" + required_output_guidance2
        prompt += answer_format_guidance

        json_resp = self.__get_response(prompt)
        self.__target_id = int(json_resp['Target State'][5:])
        self.__target_func = json_resp['Target Function']

        self.logger.info(f"Try to find path from Cluster{self.__utg.current_cluster.get_id()} to Cluster{self.__target_id}")
        # find cluster by id
        target_cluster: Optional['StateCluster'] = self.__utg.find_cluster_by_id(self.__target_id)
        if target_cluster is None:
            self.__future.set_result((-1, self.__target_func))
        else:
            # int, str
            target_state = target_cluster.get_target_state(self.__target_func)
            self.__future.set_result((target_state.get_id() if target_state else -1, self.__target_func))

    def __ask_for_test_function(self, payload: QuestionPayload):
        self.logger.info("Ask for testing function")

        prompt = self.__start_prompt + input_explanation_test
        html = payload.state.to_html()
        prompt += f"\n```Page Description\n{html}```\n"

        # function to test
        prompt += f"The target function I want to test is: {self.__target_func}\n"

        # provide executed events
        if self.__executed_events:
            joined = ',\n'.join(self.__executed_events)
            prompt += f"\nI have already executed: [{joined}]\n"

        # Ask which widget to click
        prompt += f"{required_output_test}\n{answer_format_test}\n"
        if self.__executed_events:
            prompt += answer_format_test_empty

        json_resp = self.__get_response(prompt)

        widget_id = int(json_resp['Element Id'])
        act_type = ActionType.get_type_by_value(int(json_resp['Action Type']) + ActionType.CLICK.value)

        if widget_id == -1:
            self.__future.set_result(None)
            return

        ret = payload.state.find_event_by_id_and_type(widget_id, act_type)
        if ret:
            # set text to InputEvent
            if 'Input' in json_resp:
                input_text = json_resp['Input']
                if isinstance(ret, SetTextEvent):
                    ret.text = input_text
                else:
                    self.logger.warning(f"Can't set text to event:{ret.to_description()}")
            # extract corresponding line in html
            for line in html.splitlines():
                if f"id={widget_id}" in line:
                    s = ret.to_description(html=line.split('\t')[-1])
                    self.logger.debug(s)
                    self.__executed_events.append(ret.to_description(html=line.split('\t')[-1]))
                    break
        # None type will be handled by utg_based_policy
        self.__future.set_result(ret)

    def __ask_for_reanalysis(self, payload: QuestionPayload):
        self.logger.info(f"Ask for Reanalysis of Cluster{payload.cluster.get_id()}")

        prompt: str = self.__start_prompt + input_explanation_reanalysis1
        prompt += "```Overview and Function List\n"
        prompt += json.dumps(payload.cluster.to_json(reanalysis=True), ensure_ascii=False, indent=4)
        prompt += "\n```\n"

        prompt += input_explanation_reanalysis2
        prompt += "```Controls in HTML Description\n"

        # get different widgets
        widgets_dict: dict[int, WidgetInfo] = {}
        id = 1
        root_state = payload.cluster.get_root_state()
        for state in payload.cluster.get_states():
            # allocate different id for every widget
            for widget in state.diff_widgets(root_state):
                widgets_dict[id] = WidgetInfo(function='', state=state, importance=-1, widget=widget)
                id += 1

        if len(widgets_dict) == 0:
            self.logger.warning(f"All states are exactly the same sa root state, no different widgets to analysis")
            return

        # remove duplicate ones
        unique_widgets: dict[str, list[int]] = {}
        for id in widgets_dict.keys():
            html = widgets_dict[id]['widget'].to_html(id=0)
            if html not in unique_widgets:
                unique_widgets[html] = [id]
            else:
                unique_widgets[html].append(id)

        # generate widget list in html
        for ws in unique_widgets.values():
            widget_id = ws[0]
            prompt += widgets_dict[widget_id]['widget'].to_html(id=widget_id)

        prompt += "```\n"
        # required output and answer format
        prompt += required_output_reanalysis + answer_format_reanalysis
        # rank clusters and functions

        json_resp = self.__get_response(prompt)

        # process response
        # update function list, record corresponding state, set function to widget
        # no need to set listener to action,
        # because listener has already been set when other states joined to this cluster
        payload.cluster.update_from_reanalysis(json_resp, unique_widgets, widgets_dict)
        # TODO update top clusters

    def __get_response(self, prompt: str) -> dict:
        save_content_to_file(self.__QA_file, title='Prompt', content=prompt)
        for attempt in range(1, self.REQUEST_ATTEMPTS + 1):
            started = time.monotonic()
            try:
                completion = self.__client.chat.completions.create(
                    temperature=0, messages=[{"role": "user", "content": prompt}], model=self.MODEL_STR,
                )
            except Exception as exc:
                status = getattr(exc, 'status_code', None)
                self.logger.warning("[GUIModel] attempt_failed attempt=%d error=%s status=%s",
                                    attempt, type(exc).__name__, status)
                if status in (400, 401, 403, 404, 422):
                    break
            else:
                response = self.__record_response(completion, time.monotonic() - started)
                try:
                    start, end = response.find('{'), response.rfind('}')
                    if start == -1 or end == -1:
                        raise ValueError('missing JSON object')
                    result = json.loads(response[start:end + 1])
                    if isinstance(result, dict):
                        return result
                except ValueError:
                    self.logger.warning("[GUIModel] attempt_failed attempt=%d error=InvalidResponse", attempt)
            if attempt < self.REQUEST_ATTEMPTS:
                time.sleep(3)
        raise GUIRequestError('GUI model request failed')

    def __record_response(self, completion, elapsed):
        if completion is None:
            return ''
        if completion.usage is not None:
            record = {"model": completion.model, "usage": completion.usage.model_dump()}
            with open(os.path.join(self.__app.output_dir, 'token-usage.jsonl'), 'a', encoding='utf-8') as file:
                file.write(json.dumps(record) + "\n")
        response = completion.choices[0].message.content if completion.choices else None
        if not isinstance(response, str):
            return ''
        with open(os.path.join(self.__app.output_dir, 'LLM-Interaction.txt'), 'a', encoding='utf-8') as file:
            file.write(f"{elapsed:.5f}, {len(response)}\n")
        self.logger.info("Get response: %s", json.dumps(response, ensure_ascii=False))
        save_content_to_file(self.__QA_file, title='Response', content=response)
        return response

    def set_future(self, future):
        self.__future = future

    def add_tested_function(self):
        """
        Add target function to tested functions in agent,
        also mark the function in the corresponding cluster as tested
        """
        self.__tested_functions.add(self.__target_func)
        cluster = self.__utg.find_cluster_by_id(self.__target_id)
        if cluster:
            cluster.update_tested_function(self.__target_func)
        else:
            self.logger.warning(f"Can't find Cluster{self.__target_id} when marking function({self.__target_func}) as tested")

    def clear_executed_events(self):
        self.__executed_events.clear()
