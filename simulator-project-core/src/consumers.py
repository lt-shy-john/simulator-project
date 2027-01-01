import json
import asyncio
import subprocess
from pathlib import Path
import re

from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from djangochannelsrestframework.generics import GenericAsyncAPIConsumer
from djangochannelsrestframework.observer import model_observer
from djangochannelsrestframework.observer.generics import ObserverModelInstanceMixin, action
from django.conf import settings
from .util import customLogger

from .models import Simulation
from .models import Agent
# from .serializers import MessageSerializer, RoomSerializer, UserSerializer
from djangochannelsrestframework.mixins import (
    ListModelMixin,
    RetrieveModelMixin,
    PatchModelMixin,
    UpdateModelMixin,
    CreateModelMixin,
    DeleteModelMixin,
)


class SimulationConsumer(ObserverModelInstanceMixin, GenericAsyncAPIConsumer):
    # queryset = Simulation.objects.all()
    # serializer_class = RoomSerializer
    # lookup_field = "pk"

    # Must start with a letter or digit; then letters, digits, dot, underscore, hyphen.
    SAFE_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

    async def connect(self):
        await self.accept()
        print("Connected to simulation core. ")

    async def disconnect(self, code):
        print(f"Disconnected with simulation core with code {code}. ")
        # if hasattr(self, "room_subscribe"):
        #     await self.remove_user_from_room(self.room_subscribe)
        #     await self.notify_users()
        await super().disconnect(code)

    def message_wrapper(self, request_id, message):
        return json.dumps({"simulation_run_id": request_id, "message": message})

    def clean_filename(value: object) -> str | None:
        """Turn a user-supplied simulation name into a safe output-file prefix.

        Runs of characters that are not letters, digits, underscore, dot or hyphen
        (spaces included) become a single hyphen, so "Test Simulation" becomes
        "Test-Simulation". Leading separators are stripped, which also blocks values
        like "..\\x" or "-rf" being read as a path or an option.

        Args:
            value: Raw value from the client (may be None, "", or a non-string).

        Returns:
            A sanitised prefix of at most 64 characters, or None if nothing usable remains.
        """
        if not isinstance(value, str):
            return None
        cleaned = re.sub(r"[^\w.-]+", "-", value.strip())  # \w also keeps accented/non-Latin letters
        cleaned = cleaned.lstrip("-._")[:64].rstrip("-._")
        return cleaned or None

    # In settings.py (adjust to your layout / read from an env var):
    # SIMULATOR_DIR = Path(r"C:\Users\jy191\PycharmProjects\simulator-project\simulator-project-simulator")
    # SIMULATOR_PYTHON = SIMULATOR_DIR / ".venv" / "Scripts" / "python.exe"

    @action()
    async def run(self, request_id, **kwargs):
        """Run the simulator as a subprocess and stream its output over the WebSocket.

        Args:
            request_id: Identifier used to wrap messages sent back to the client.
            filename: Output filename, used as the prefix with the datetime ran.
        """
        simulator_dir = Path(settings.SIMULATOR_DIR)
        cmd = [
            str(settings.SIMULATOR_PYTHON),  # the simulator's own venv
            "-u",
            str(simulator_dir / "simulator.py"),
            "-c",
            str(simulator_dir / "test_config.txt"),  # absolute, so it doesn't depend on cwd
        ]

        raw_name = kwargs.get("filename")
        filename = SimulationConsumer.clean_filename(raw_name)
        if filename:
            cmd += ["-f", filename]
        elif raw_name not in (None, ""):
            await self.send(self.message_wrapper(
                request_id, f"Ignoring invalid filename {raw_name!r}; using the default. "
            ))

        cmd.append("run")

        process = subprocess.Popen(
            cmd,
            cwd=simulator_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        await self.send(self.message_wrapper(request_id, "Running script. "))

        while True:
            # readline() blocks, so run it in a thread to keep the event loop free
            line = await asyncio.to_thread(process.stdout.readline)
            if not line:  # EOF: process closed stdout
                break
            print(line, end="")
            await self.send(self.message_wrapper(request_id, line))

        process.wait()
        await self.send(self.message_wrapper(request_id, "Process finished. "))
        await self.close(code=1000)

    # @action()
    # async def join_room(self, pk, **kwargs):
    #     self.room_subscribe = pk
    #     await self.add_user_to_room(pk)
    #     await self.notify_users()
    #
    # @action()
    # async def leave_room(self, pk, **kwargs):
    #     await self.remove_user_from_room(pk)
    #
    # @action()
    # async def create_message(self, message, **kwargs):
    #     room: Room = await self.get_room(pk=self.room_subscribe)
    #     await database_sync_to_async(Message.objects.create)(
    #         room=room,
    #         user=self.scope["user"],
    #         text=message
    #     )
    #
    # @action()
    # async def subscribe_to_messages_in_room(self, pk, request_id, **kwargs):
    #     await self.message_activity.subscribe(room=pk, request_id=request_id)
    #
    # @model_observer(Message)
    # async def message_activity(
    #     self,
    #     message,
    #     observer=None,
    #     subscribing_request_ids = [],
    #     **kwargs
    # ):
    #     """
    #     This is evaluated once for each subscribed consumer.
    #     The result of `@message_activity.serializer` is provided here as the message.
    #     """
    #     # since we provide the request_id when subscribing we can just loop over them here.
    #     for request_id in subscribing_request_ids:
    #         message_body = dict(request_id=request_id)
    #         message_body.update(message)
    #         await self.send_json(message_body)
    #
    # @message_activity.groups_for_signal
    # def message_activity(self, instance: Message, **kwargs):
    #     yield 'room__{instance.room_id}'
    #     yield f'pk__{instance.pk}'
    #
    # @message_activity.groups_for_consumer
    # def message_activity(self, room=None, **kwargs):
    #     if room is not None:
    #         yield f'room__{room}'
    #
    # @message_activity.serializer
    # def message_activity(self, instance:Message, action, **kwargs):
    #     """
    #     This is evaluated before the update is sent
    #     out to all the subscribing consumers.
    #     """
    #     return dict(data=MessageSerializer(instance).data, action=action.value, pk=instance.pk)
    #
    # async def notify_users(self):
    #     room: Room = await self.get_room(self.room_subscribe)
    #     for group in self.groups:
    #         await self.channel_layer.group_send(
    #             group,
    #             {
    #                 'type':'update_users',
    #                 'usuarios':await self.current_users(room)
    #             }
    #         )
    #
    # async def update_users(self, event: dict):
    #     await self.send(text_data=json.dumps({'usuarios': event["usuarios"]}))
    #
    # @database_sync_to_async
    # def get_room(self, pk: int) -> Room:
    #     return Room.objects.get(pk=pk)
    #
    # @database_sync_to_async
    # def current_users(self, room: Room):
    #     return [UserSerializer(user).data for user in room.current_users.all()]
    #
    # @database_sync_to_async
    # def remove_user_from_room(self, room):
    #     user: User = self.scope["user"]
    #     user.current_rooms.remove(room)
    #
    # @database_sync_to_async
    # def add_user_to_room(self, pk):
    #     user: User = self.scope["user"]
    #     if not user.current_rooms.filter(pk=self.room_subscribe).exists():
    #         user.current_rooms.add(Room.objects.get(pk=pk))